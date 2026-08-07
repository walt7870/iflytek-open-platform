import unittest

from werkzeug.datastructures import MultiDict

from server.online.file_transcription import _llm_speaker_params
from server.online.voiceprint_params import normalize_feature_ids


class TranscriptionVoiceprintParamsTest(unittest.TestCase):
    def test_realtime_feature_ids_are_trimmed_and_deduplicated(self):
        self.assertEqual(normalize_feature_ids(' feature-1,feature-2,feature-1 '), 'feature-1,feature-2')

    def test_file_voiceprints_force_voice_role_type(self):
        params = _llm_speaker_params(MultiDict({
            'role_type': '0',
            'role_num': '2',
            'feature_ids': 'feature-1,feature-2',
        }))
        self.assertEqual(params, {
            'roleType': '3',
            'roleNum': '2',
            'featureIds': 'feature-1,feature-2',
        })

    def test_file_voice_role_type_requires_feature_id(self):
        with self.assertRaisesRegex(ValueError, '至少选择一个声纹'):
            _llm_speaker_params(MultiDict({'role_type': '3'}))


if __name__ == '__main__':
    unittest.main()
