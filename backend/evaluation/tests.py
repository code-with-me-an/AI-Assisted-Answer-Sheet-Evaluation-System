from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

import jwt
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from .models import (
    Evaluation, Examination, ExamStudent, Question,
    ReferenceAnswer, Result, Student, StudentAnswer, Teacher,
)
from .services.asag.scoring import calculate_evaluation_scores
from .services.asag_evaluator import evaluate_answer


def fake_evaluate_answer(reference_answer, student_answer, reference_facts=None, max_marks=10.0):
    """Stand-in for the grading engine: same output shape, fixed result, no models needed."""
    fact = {
        'order_index': 0,
        'fact': 'Polymorphism allows objects of different classes to respond to the same interface',
        'matched_sentence': student_answer,
        'similarity': 0.9,
        'label': 'supported',
        'probabilities': {'entailment': 0.95, 'neutral': 0.04, 'contradiction': 0.01},
    }
    return calculate_evaluation_scores([fact], whole_similarity=0.9, max_marks=max_marks)


@override_settings(
    SUPABASE_JWT_ISSUER='https://example.supabase.co/auth/v1',
    SUPABASE_JWT_AUDIENCE='authenticated',
    SUPABASE_JWT_SECRET='test-only-jwt-secret-with-at-least-32-bytes',
)
class AutoGradePhase1BackendTests(TestCase):
    def setUp(self):
        self.client_a = APIClient()
        self.client_b = APIClient()
        self.user_a_id = uuid4()
        self.user_b_id = uuid4()

        self.token_a = self._make_token(self.user_a_id, 'teacher_a@example.com', 'Prof. Alice')
        self.token_b = self._make_token(self.user_b_id, 'teacher_b@example.com', 'Prof. Bob')

        self.client_a.credentials(HTTP_AUTHORIZATION=f'Bearer {self.token_a}')
        self.client_b.credentials(HTTP_AUTHORIZATION=f'Bearer {self.token_b}')

    def _make_token(self, user_id, email, name):
        claims = {
            'sub': str(user_id),
            'email': email,
            'user_metadata': {'name': name},
            'aud': 'authenticated',
            'iss': 'https://example.supabase.co/auth/v1',
            'exp': datetime.now(timezone.utc) + timedelta(minutes=15),
        }
        return jwt.encode(claims, 'test-only-jwt-secret-with-at-least-32-bytes', algorithm='HS256')

    def test_asag_evaluator_ranks_answers_sensibly(self):
        ref = "Polymorphism allows objects of different classes to respond to the same interface."
        good = evaluate_answer(
            reference_answer=ref,
            student_answer="Polymorphism is when objects of different classes share the same common interface.",
            max_marks=10.0,
        )
        poor = evaluate_answer(
            reference_answer=ref, student_answer="It is a programming method.", max_marks=10.0,
        )
        wrong = evaluate_answer(
            reference_answer=ref,
            student_answer="Polymorphism means a class cannot share an interface with other classes.",
            max_marks=10.0,
        )

        for result in (good, poor, wrong):
            self.assertIn('fact_results', result)
            self.assertIn('nli', result)
            self.assertGreaterEqual(result['awarded_marks'], 0.0)
            self.assertLessEqual(result['awarded_marks'], 10.0)

        # A good paraphrase beats a vague answer, which beats a contradicting one.
        self.assertGreater(good['awarded_marks'], poor['awarded_marks'])
        self.assertGreater(poor['awarded_marks'], wrong['awarded_marks'])

        # The contradicting answer is flagged; the vague one is missing the fact.
        self.assertEqual(wrong['contradicted'], 1)
        self.assertEqual(poor['missing'], 1)
        self.assertEqual(good['missing'] + good['contradicted'], 0)

    def test_missing_or_invalid_token_returns_401(self):
        anonymous = APIClient()
        self.assertEqual(anonymous.get('/api/dashboard/').status_code, 401)

        bad_token = APIClient()
        bad_token.credentials(HTTP_AUTHORIZATION='Bearer not.a.token')
        self.assertEqual(bad_token.get('/api/dashboard/').status_code, 401)

    def _token_with(self, secret=None, algorithm='HS256', **overrides):
        claims = {
            'sub': str(uuid4()),
            'email': 'attacker@example.com',
            'aud': 'authenticated',
            'iss': 'https://example.supabase.co/auth/v1',
            'exp': datetime.now(timezone.utc) + timedelta(minutes=15),
        }
        claims.update(overrides)
        return jwt.encode(claims, secret, algorithm=algorithm)

    def _status_with_token(self, token):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')
        return client.get('/api/dashboard/').status_code

    @override_settings(DEBUG=True, SUPABASE_JWT_SECRET='')
    def test_forged_token_rejected_even_when_debug_is_on(self):
        forged = self._token_with('some-attacker-secret-some-attacker-secret')
        self.assertEqual(self._status_with_token(forged), 401)

    @override_settings(DEBUG=True, SUPABASE_JWKS_URL='http://127.0.0.1:9/jwks.json')
    def test_forged_asymmetric_token_rejected_when_jwks_unreachable(self):
        from cryptography.hazmat.primitives.asymmetric import rsa
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        forged = self._token_with(key, algorithm='RS256')
        self.assertEqual(self._status_with_token(forged), 401)

    def test_unsigned_token_rejected(self):
        self.assertEqual(self._status_with_token(self._token_with(None, algorithm='none')), 401)

    def test_wrong_audience_or_issuer_rejected(self):
        secret = 'test-only-jwt-secret-with-at-least-32-bytes'
        self.assertEqual(self._status_with_token(self._token_with(secret, aud='anon')), 401)
        self.assertEqual(
            self._status_with_token(self._token_with(secret, iss='https://evil.example/auth/v1')), 401)

    def test_grading_endpoints_are_rate_limited(self):
        from unittest.mock import patch
        from django.core.cache import cache
        from rest_framework.throttling import ScopedRateThrottle

        cache.clear()
        with patch.dict(ScopedRateThrottle.THROTTLE_RATES, {'grading': '2/min'}):
            codes = [
                self.client_a.post('/api/evaluate/', {}, format='json').status_code
                for _ in range(3)
            ]
        self.assertNotEqual(codes[0], 429)
        self.assertEqual(codes[-1], 429)

    def test_finalized_exam_cannot_be_overwritten_through_draft_id(self):
        payload = {
            'exam_name': 'Final Exam',
            'subject': 'Biology',
            'exam_date': '2026-10-24',
            'questions': [
                {
                    'question_number': 1,
                    'question_text': 'What is mitosis?',
                    'max_marks': '5.00',
                    'question_type': 'descriptive',
                    'reference_answer': 'Mitosis is a process of cell division.',
                },
            ],
            'students': [
                {'full_name': 'John Doe', 'roll_number': 'STU001', 'email': 'john@example.com'},
            ],
        }
        created = self.client_a.post('/api/exams/', payload, format='json')
        self.assertEqual(created.status_code, 201)
        exam_id = created.data['examination_id']
        question_pk = Examination.objects.get(examination_id=exam_id).questions.get().pk

        res = self.client_a.post('/api/exams/', dict(payload, draft_id=exam_id), format='json')

        self.assertEqual(res.status_code, 404)
        exam = Examination.objects.get(examination_id=exam_id)
        self.assertTrue(exam.questions.filter(pk=question_pk).exists())
        self.assertEqual(exam.assignments.count(), 1)

    def test_registry_loads_each_model_once_even_with_concurrent_requests(self):
        import sys
        import threading
        import time
        import types
        from .services.asag.models import ModelRegistry

        constructed = []

        class FakeSentenceTransformer:
            def __init__(self, name):
                time.sleep(0.2)          # a slow load, so the threads overlap
                constructed.append(name)

        fake_module = types.SimpleNamespace(SentenceTransformer=FakeSentenceTransformer)
        registry = ModelRegistry()
        with patch.dict(sys.modules, {'sentence_transformers': fake_module}):
            threads = [threading.Thread(target=registry.get_sbert) for _ in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

        self.assertEqual(len(constructed), 1)

    def test_teacher_profile_sync(self):
        res = self.client_a.get('/api/auth/profile/')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['name'], 'Prof. Alice')
        self.assertEqual(res.data['email'], 'teacher_a@example.com')

        # Update profile name
        update_res = self.client_a.patch('/api/auth/profile/', {'name': 'Professor Alice Smith'})
        self.assertEqual(update_res.status_code, 200)
        self.assertEqual(update_res.data['name'], 'Professor Alice Smith')

    def test_create_exam_with_questions_and_students(self):
        payload = {
            'exam_name': 'Midterm Biology',
            'subject': 'Biology',
            'exam_date': '2026-10-24',
            'questions': [
                {
                    'question_number': 1,
                    'question_text': 'What is photosynthesis?',
                    'max_marks': '10.00',
                    'question_type': 'descriptive',
                    'reference_answer': 'Photosynthesis is the process by which plants convert light energy into chemical energy using chlorophyll.',
                    'key_concepts': ['chlorophyll', 'light energy', 'chemical energy'],
                },
                {
                    'question_number': 2,
                    'question_text': 'What is mitosis?',
                    'max_marks': '5.00',
                    'question_type': 'descriptive',
                    'reference_answer': 'Mitosis is a process of cell division producing two identical daughter cells.',
                    'key_concepts': ['cell division', 'daughter cells'],
                },
            ],
            'students': [
                {
                    'full_name': 'John Doe',
                    'roll_number': 'STU001',
                    'email': 'john@example.com',
                },
                {
                    'full_name': 'Jane Smith',
                    'roll_number': 'STU002',
                    'email': 'jane@example.com',
                },
            ],
        }

        res = self.client_a.post('/api/exams/', payload, format='json')
        self.assertEqual(res.status_code, 201)
        exam_id = res.data['examination_id']
        self.assertEqual(res.data['exam_name'], 'Midterm Biology')
        self.assertEqual(len(res.data['questions']), 2)
        self.assertEqual(len(res.data['students']), 2)

        # Verify DB records
        exam = Examination.objects.get(examination_id=exam_id)
        self.assertEqual(exam.teacher.supabase_user_id, self.user_a_id)
        self.assertEqual(exam.questions.count(), 2)
        self.assertEqual(exam.assignments.count(), 2)

        q1 = exam.questions.get(question_number=1)
        self.assertEqual(q1.reference_answers.first().answer_text, payload['questions'][0]['reference_answer'])

        # Verify Past Exams list
        list_res = self.client_a.get('/api/exams/')
        self.assertEqual(list_res.status_code, 200)
        self.assertEqual(len(list_res.data), 1)
        self.assertEqual(list_res.data[0]['examination_id'], exam_id)

    @patch('evaluation.api.views.evaluate_answer', side_effect=fake_evaluate_answer)
    def test_evaluation_review_and_finalize_workflow(self, mock_evaluate):
        # 1. Create exam
        create_res = self.client_a.post('/api/exams/', {
            'exam_name': 'Computer Science 101',
            'subject': 'CS',
            'exam_date': '2026-11-01',
            'questions': [
                {
                    'question_number': 1,
                    'question_text': 'Explain polymorphism in OOP.',
                    'max_marks': '10.00',
                    'question_type': 'descriptive',
                    'reference_answer': 'Polymorphism allows objects of different classes to respond to the same interface.',
                    'key_concepts': ['objects', 'interface', 'classes'],
                }
            ],
            'students': [
                {
                    'full_name': 'Alan Turing',
                    'roll_number': 'CS001',
                    'email': 'alan@example.com',
                }
            ],
        }, format='json')
        self.assertEqual(create_res.status_code, 201)
        exam_id = create_res.data['examination_id']
        question_id = create_res.data['questions'][0]['question_id']
        student_id = create_res.data['students'][0]['student_id']

        # 2. Evaluate plain text student answer
        eval_payload = {
            'question_id': question_id,
            'student_id': student_id,
            'student_answer': 'Polymorphism in OOP is when classes share a common interface for objects.',
        }
        eval_res = self.client_a.post(f'/api/exams/{exam_id}/evaluate/', eval_payload, format='json')
        self.assertEqual(eval_res.status_code, 200)
        mock_evaluate.assert_called_once()
        self.assertEqual(eval_res.data['aiScore'], 9.6)
        self.assertIn('analysis', eval_res.data)
        evaluation_id = eval_res.data['evaluation_id']

        # Verify StudentAnswer was persisted
        student_ans = StudentAnswer.objects.filter(
            exam_student__examination_id=exam_id,
            exam_student__student_id=student_id,
            question_id=question_id,
        ).first()
        self.assertIsNotNone(student_ans)
        self.assertEqual(student_ans.answer_text, eval_payload['student_answer'])

        # 3. Teacher reviews evaluation and adjusts marks/feedback
        review_payload = {
            'awarded_marks': '9.50',
            'feedback': 'Good answer with strong coverage.',
            'reason': 'Slight phrasing difference.',
        }
        review_res = self.client_a.patch(f'/api/evaluations/{evaluation_id}/', review_payload, format='json')
        self.assertEqual(review_res.status_code, 200)
        self.assertEqual(review_res.data['finalScore'], 9.5)
        self.assertEqual(review_res.data['reason'], 'Slight phrasing difference.')

        # 4. Finalize result
        finalize_res = self.client_a.post(f'/api/exams/{exam_id}/students/{student_id}/finalize/')
        self.assertEqual(finalize_res.status_code, 200)
        self.assertEqual(Decimal(str(finalize_res.data['total_marks'])), Decimal('9.50'))
        self.assertEqual(Decimal(str(finalize_res.data['percentage'])), Decimal('95.00'))
        self.assertEqual(finalize_res.data['grade'], 'A')

        # 5. Verify exam detail reflects reviewed/finalized state
        detail_res = self.client_a.get(f'/api/exams/{exam_id}/')
        self.assertEqual(detail_res.status_code, 200)
        self.assertEqual(detail_res.data['evaluated_count'], 1)
        self.assertEqual(detail_res.data['students'][0]['status'], 'reviewed')
        self.assertEqual(detail_res.data['students'][0]['score'], 9.5)

    def test_authorization_teacher_scoping(self):
        # Teacher A creates exam
        create_res = self.client_a.post('/api/exams/', {
            'exam_name': 'Private Exam A',
            'subject': 'Math',
            'exam_date': '2026-10-15',
            'questions': [
                {
                    'question_number': 1,
                    'question_text': 'What is 2+2?',
                    'max_marks': '5.00',
                    'question_type': 'descriptive',
                    'reference_answer': '4',
                    'key_concepts': ['4'],
                }
            ],
            'students': [
                {
                    'full_name': 'Alice Student',
                    'roll_number': 'M001',
                    'email': 'm001@example.com',
                }
            ],
        }, format='json')
        exam_a_id = create_res.data['examination_id']

        # Teacher B must not see Teacher A's exam in list
        list_b = self.client_b.get('/api/exams/')
        self.assertEqual(list_b.status_code, 200)
        self.assertEqual(len(list_b.data), 0)

        # Teacher B cannot get Teacher A's exam detail
        detail_b = self.client_b.get(f'/api/exams/{exam_a_id}/')
        self.assertEqual(detail_b.status_code, 404)

        # Teacher B cannot evaluate Teacher A's exam
        eval_b = self.client_b.post(f'/api/exams/{exam_a_id}/evaluate/', {
            'question_id': create_res.data['questions'][0]['question_id'],
            'student_id': create_res.data['students'][0]['student_id'],
            'student_answer': '4',
        }, format='json')
        self.assertEqual(eval_b.status_code, 404)

    def test_draft_persistence_and_update(self):
        # 1. Save partial exam as draft
        draft_payload = {
            'is_draft': True,
            'exam_name': 'Draft Midterm',
            'subject': 'Physics',
            'exam_date': '2026-11-20',
            'questions': [
                {
                    'question_number': 1,
                    'question_text': 'Define inertia.',
                    'max_marks': '5.00',
                    'question_type': 'descriptive',
                    'reference_answer': 'Inertia is the resistance of any physical object to any change in its velocity.',
                }
            ],
            'students': [],
        }
        res = self.client_a.post('/api/exams/', draft_payload, format='json')
        self.assertEqual(res.status_code, 201)
        draft_id = res.data['examination_id']
        self.assertTrue(res.data['is_draft'])

        # 2. Update existing draft and convert to published exam with assigned student
        publish_payload = {
            'draft_id': draft_id,
            'is_draft': False,
            'exam_name': 'Final Midterm Physics',
            'subject': 'Physics',
            'exam_date': '2026-11-20',
            'questions': [
                {
                    'question_number': 1,
                    'question_text': 'Define inertia.',
                    'max_marks': '5.00',
                    'question_type': 'descriptive',
                    'reference_answer': 'Inertia is the resistance of any physical object to any change in its velocity.',
                }
            ],
            'students': [
                {
                    'full_name': 'Isaac Newton',
                    'roll_number': 'PHY001',
                    'email': 'newton@example.com',
                }
            ],
        }
        update_res = self.client_a.post('/api/exams/', publish_payload, format='json')
        self.assertEqual(update_res.status_code, 201)
        self.assertEqual(update_res.data['examination_id'], draft_id)
        self.assertEqual(update_res.data['exam_name'], 'Final Midterm Physics')
        self.assertFalse(update_res.data['is_draft'])
        self.assertEqual(len(update_res.data['students']), 1)

    def test_candidate_facts_generation_endpoint(self):
        res = self.client_a.post('/api/reference-answers/generate-facts/', {
            'reference_answer': '1. Mitochondria are the powerhouse of the cell. 2. They produce ATP through cellular respiration.',
        }, format='json')
        self.assertEqual(res.status_code, 200)
        self.assertIn('facts', res.data)
        self.assertGreaterEqual(len(res.data['facts']), 2)

    def test_reference_facts_crud_and_approval(self):
        # 1. Create an exam
        exam_res = self.client_a.post('/api/exams/', {
            'exam_name': 'Chemistry Exam',
            'subject': 'Chemistry',
            'exam_date': '2026-10-30',
            'questions': [
                {
                    'question_number': 1,
                    'question_text': 'Explain ionic bonding.',
                    'max_marks': '10.00',
                    'question_type': 'descriptive',
                    'reference_answer': 'Ionic bonding involves the transfer of valence electrons between atoms. It forms positively and negatively charged ions.',
                    'reference_facts': [
                        'Ionic bonding involves electron transfer between atoms',
                        'It forms positively and negatively charged ions',
                    ],
                }
            ],
            'students': [
                {
                    'full_name': 'Marie Curie',
                    'roll_number': 'CHEM001',
                    'email': 'marie@example.com',
                }
            ],
        }, format='json')
        self.assertEqual(exam_res.status_code, 201)
        ref_id = exam_res.data['questions'][0]['reference_answer']['reference_id']

        # 2. Get facts for reference answer
        facts_res = self.client_a.get(f'/api/reference-answers/{ref_id}/facts/')
        self.assertEqual(facts_res.status_code, 200)
        self.assertEqual(len(facts_res.data['facts']), 2)
        fact_1_id = facts_res.data['facts'][0]['fact_id']

        # 3. Add a new fact manually
        add_fact_res = self.client_a.post(f'/api/reference-answers/{ref_id}/facts/', {
            'fact_text': 'The resulting electrostatic attraction holds the lattice together',
            'order_index': 2,
        }, format='json')
        self.assertEqual(add_fact_res.status_code, 201)
        self.assertEqual(add_fact_res.data['fact_text'], 'The resulting electrostatic attraction holds the lattice together')

        # 4. Edit a fact
        edit_fact_res = self.client_a.patch(f'/api/reference-facts/{fact_1_id}/', {
            'fact_text': 'Ionic bonding involves the complete transfer of valence electrons',
        }, format='json')
        self.assertEqual(edit_fact_res.status_code, 200)
        self.assertEqual(edit_fact_res.data['fact_text'], 'Ionic bonding involves the complete transfer of valence electrons')

        # 5. Approve facts
        approve_res = self.client_a.post(f'/api/reference-answers/{ref_id}/approve-facts/', {
            'facts': [
                'Ionic bonding involves the complete transfer of valence electrons',
                'It forms positively and negatively charged ions',
            ]
        }, format='json')
        self.assertEqual(approve_res.status_code, 200)
        self.assertTrue(approve_res.data['is_approved'])
        self.assertEqual(len(approve_res.data['facts']), 2)

    def test_asag_evaluation_scenarios(self):
        ref_answer = "Water expands when it freezes due to the hexagonal crystal structure of ice."
        approved_facts = [
            "Water expands when it freezes",
            "Expansion occurs due to the hexagonal crystal structure of ice",
        ]

        # 1. Paraphrased / Supported Answer
        eval_paraphrased = evaluate_answer(
            reference_answer=ref_answer,
            student_answer="When water freezes it increases in volume because ice molecules form a hexagonal crystal lattice.",
            reference_facts=approved_facts,
            max_marks=10.0,
        )
        self.assertGreaterEqual(eval_paraphrased['awarded_marks'], 7.0)
        self.assertGreaterEqual(eval_paraphrased['supported'], 1)

        # 2. Contradicted Answer
        eval_contradicted = evaluate_answer(
            reference_answer=ref_answer,
            student_answer="Water contracts when it freezes and does not expand.",
            reference_facts=approved_facts,
            max_marks=10.0,
        )
        self.assertGreaterEqual(eval_contradicted['contradicted'], 1)
        self.assertLess(eval_contradicted['awarded_marks'], 5.0)

        # 3. Empty / Blank Answer
        eval_empty = evaluate_answer(
            reference_answer=ref_answer,
            student_answer="",
            reference_facts=approved_facts,
            max_marks=10.0,
        )
        self.assertEqual(eval_empty['awarded_marks'], 0.0)
        self.assertIn('No answer provided', eval_empty['feedback'])

        # 4. Completely Irrelevant Answer
        eval_irrelevant = evaluate_answer(
            reference_answer=ref_answer,
            student_answer="The French Revolution began in 1789 with the storming of the Bastille.",
            reference_facts=approved_facts,
            max_marks=10.0,
        )
        self.assertLessEqual(eval_irrelevant['awarded_marks'], 2.0)

