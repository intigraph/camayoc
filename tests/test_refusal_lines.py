"""A refused write names each refusing property and labels warnings."""
import unittest

from camayoc_cli import quipu

DUE = 'http://example.test/ns#traceabilityDueAt'
TEXT = 'http://example.test/ns#verbatimText'


def issue(severity, message, path=None):
    return {'severity': severity, 'message': message, 'path': path}


class RefusalLines(unittest.TestCase):
    def test_same_message_on_two_properties_stays_two_lines(self):
        lines = quipu.refusal_lines([issue('Violation', 'MinCount(1) not satisfied', DUE),
                                     issue('Violation', 'MinCount(1) not satisfied', TEXT)])
        self.assertEqual(lines, [f'MinCount(1) not satisfied ({DUE})',
                                 f'MinCount(1) not satisfied ({TEXT})'])

    def test_warning_is_last_and_labelled_when_a_violation_refused(self):
        lines = quipu.refusal_lines([issue('Warning', 'Untraced directive'),
                                     issue('Violation', 'MinCount(1) not satisfied', DUE)])
        self.assertEqual(lines[0], f'MinCount(1) not satisfied ({DUE})')
        self.assertEqual(lines[1], 'warning, not the cause of the refusal: Untraced directive')

    def test_only_warnings_are_reported_unlabelled(self):
        self.assertEqual(quipu.refusal_lines([issue('Warning', 'Untraced directive')]),
                         ['Untraced directive'])

    def test_missing_severity_counts_as_refusing_and_no_message_names_component(self):
        lines = quipu.refusal_lines([{'path': DUE, 'component': 'sh:MinCountConstraintComponent'}])
        self.assertEqual(lines, [f'violates sh:MinCountConstraintComponent ({DUE})'])

    def test_a_message_that_names_its_property_is_left_as_written(self):
        plain = 'Not recorded: a directive needs the rule as one imperative sentence (--rule).'
        self.assertEqual(quipu.refusal_lines([issue('Violation', plain, 'http://example.test/ns#rule')]), [plain])

    def test_knot_raises_with_these_lines(self):
        client = quipu.Client(base='http://127.0.0.1:9')
        client._request = lambda *a, **k: {'conforms': False, 'issues': [
            issue('Violation', 'MinCount(1) not satisfied', DUE), issue('Warning', 'Untraced directive')]}
        with self.assertRaises(quipu.Refused) as caught:
            client.knot('<urn:a> <urn:b> <urn:c> .', None, 'actor', 'source')
        self.assertEqual(caught.exception.messages[0], f'MinCount(1) not satisfied ({DUE})')
        self.assertEqual(len(caught.exception.issues), 2)


if __name__ == '__main__':
    unittest.main()
