import base64
import io
import json
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlparse

import requests
from flask import Flask

from server.online.voiceprint import (
    ISV_ACTIONS,
    VoiceprintError,
    _call_isv,
    _parse_msc_opus_frames,
    build_isv_auth_url,
    build_isv_body,
    parse_isv_response,
    voiceprint_bp,
)


class VoiceprintContractTest(unittest.TestCase):
    def test_auth_url_contains_official_hmac_fields(self):
        url = build_isv_auth_url(
            'apikeyXXXXXXXXXXXXXXXXXXXXXXXXXX',
            'apisecretXXXXXXXXXXXXXXXXXXXXXXX',
            date='Fri, 23 Apr 2021 02:35:47 GMT',
        )

        parsed = urlparse(url)
        query = parse_qs(parsed.query)
        authorization = base64.b64decode(query['authorization'][0]).decode('utf-8')

        self.assertEqual(parsed.netloc, 'api.xf-yun.com')
        self.assertEqual(parsed.path, '/v1/private/s782b4996')
        self.assertEqual(query['host'], ['api.xf-yun.com'])
        self.assertEqual(query['date'], ['Fri, 23 Apr 2021 02:35:47 GMT'])
        self.assertIn('api_key="apikeyXXXXXXXXXXXXXXXXXXXXXXXXXX"', authorization)
        self.assertIn('algorithm="hmac-sha256"', authorization)
        self.assertIn('signature="1jwQbIAKmQE7JwIH0IDxiC1pejrlN+VpHXDWOFVy5NM="', authorization)

    def test_create_feature_body_contains_lame_audio(self):
        body = build_isv_body(
            'createFeature',
            'app-id',
            {'group_id': 'demo_group', 'feature_id': 'speaker_niu', 'feature_info': '牛工'},
            lame_audio=b'mp3 bytes',
        )

        params = body['parameter']['s782b4996']
        resource = body['payload']['resource']
        self.assertEqual(params['func'], 'createFeature')
        self.assertEqual(params['groupId'], 'demo_group')
        self.assertEqual(params['featureId'], 'speaker_niu')
        self.assertEqual(resource['encoding'], 'lame')
        self.assertEqual(resource['sample_rate'], 16000)
        self.assertEqual(base64.b64decode(resource['audio']), b'mp3 bytes')

    def test_parse_response_decodes_business_payload(self):
        result = parse_isv_response({
            'header': {'code': 0, 'message': 'success', 'sid': 'sid-1'},
            'payload': {
                'searchScoreFeaRes': {
                    'text': base64.b64encode(json.dumps({'score': 0.87}).encode()).decode()
                }
            },
        }, 'searchScoreFea')

        self.assertEqual(result['sid'], 'sid-1')
        self.assertEqual(result['data']['score'], 0.87)

    def test_parse_response_rejects_business_error(self):
        encoded = base64.b64encode(json.dumps({'code': 23005, 'desc': 'group missing'}).encode()).decode()
        with self.assertRaisesRegex(VoiceprintError, 'group missing'):
            parse_isv_response({
                'header': {'code': 0, 'message': 'success', 'sid': 'sid-2'},
                'payload': {'createFeatureRes': {'text': encoded}},
            }, 'createFeature')

    def test_msc_opus_frames_use_little_endian_lengths(self):
        framed = b'\x03\x00abc\x02\x00de'
        self.assertEqual(_parse_msc_opus_frames(framed), [b'abc', b'de'])

    def test_msc_opus_frames_reject_truncated_packet(self):
        with self.assertRaisesRegex(ValueError, '不完整'):
            _parse_msc_opus_frames(b'\x04\x00abc')

    @patch('server.online.voiceprint.requests.post')
    def test_http_error_uses_structured_isv_message_and_sid(self, post):
        response = Mock()
        response.text = '{"header":{"code":10313}}'
        response.json.return_value = {
            'header': {
                'code': 10313,
                'message': 'app_id and api_key does not match',
                'sid': 'sid-auth',
            }
        }
        response.raise_for_status.side_effect = requests.HTTPError(response=response)
        post.return_value = response

        with patch.dict('os.environ', {
            'VOICEPRINT_APP_ID': 'app-id',
            'VOICEPRINT_API_KEY': 'api-key',
            'VOICEPRINT_API_SECRET': 'api-secret',
        }):
            with self.assertRaises(VoiceprintError) as caught:
                _call_isv('queryFeatureList', {'group_id': 'voiceprint_demo'})

        self.assertEqual(str(caught.exception), 'app_id and api_key does not match')
        self.assertEqual(caught.exception.code, 10313)
        self.assertEqual(caught.exception.sid, 'sid-auth')


class VoiceprintApiTest(unittest.TestCase):
    def setUp(self):
        app = Flask(__name__, template_folder='../../templates')
        app.register_blueprint(voiceprint_bp, url_prefix='/kfpt')
        app.testing = True
        self.client = app.test_client()
        self.credentials = patch.dict('os.environ', {
            'VOICEPRINT_APP_ID': 'app-id',
            'VOICEPRINT_API_KEY': 'api-key',
            'VOICEPRINT_API_SECRET': 'api-secret',
        })
        self.credentials.start()

    def tearDown(self):
        self.credentials.stop()

    @patch('server.online.voiceprint._call_isv')
    def test_create_group_calls_official_action(self, call_isv):
        call_isv.return_value = {'sid': 'sid-group', 'data': {'groupId': 'voiceprint_demo'}}

        response = self.client.post('/kfpt/api/voiceprint/groups', json={
            'group_id': 'voiceprint_demo',
            'group_name': '声纹测试库',
        })

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['group_id'], 'voiceprint_demo')
        call_isv.assert_called_once_with('createGroup', {
            'group_id': 'voiceprint_demo',
            'group_name': '声纹测试库',
            'group_info': '',
        })

    @patch('server.online.voiceprint._call_isv')
    def test_query_features_returns_server_list(self, call_isv):
        call_isv.return_value = {
            'sid': 'sid-list',
            'data': [
                {'featureId': 'speaker_niu', 'featureInfo': '牛工'},
            ],
        }

        response = self.client.get('/kfpt/api/voiceprint/groups/voiceprint_demo/features')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['features'][0]['feature_id'], 'speaker_niu')
        call_isv.assert_called_once_with('queryFeatureList', {'group_id': 'voiceprint_demo'})

    @patch('server.online.voiceprint._prepare_isv_audio')
    @patch('server.online.voiceprint._call_isv')
    def test_register_uploads_only_transcoded_lame_upstream(self, call_isv, prepare_audio):
        prepare_audio.return_value = (b'lame bytes', {
            'opus_bytes': 7,
            'pcm_bytes': 640,
            'lame_bytes': 10,
            'decode_ms': 2.0,
            'lame_encode_ms': 3.0,
        })
        call_isv.return_value = {'sid': 'sid-feature', 'data': {'featureId': 'speaker_niu'}}

        response = self.client.post('/kfpt/api/voiceprint/groups/voiceprint_demo/features', data={
            'feature_id': 'speaker_niu',
            'feature_info': '牛工',
            'client_metrics': json.dumps({'encode_ms': 4.5, 'source_bytes': 6400}),
            'audio': (io.BytesIO(b'opus-wb'), 'speaker.opus-wb'),
        }, content_type='multipart/form-data')

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload['feature_id'], 'speaker_niu')
        self.assertEqual(payload['metrics']['client']['encode_ms'], 4.5)
        self.assertEqual(base64.b64decode(payload['artifacts']['lame_base64']), b'lame bytes')
        self.assertNotIn('api-secret', json.dumps(payload))
        call_isv.assert_called_once_with('createFeature', {
            'group_id': 'voiceprint_demo',
            'feature_id': 'speaker_niu',
            'feature_info': '牛工',
        }, lame_audio=b'lame bytes')

    @patch('server.online.voiceprint._prepare_isv_audio', return_value=(b'lame', {'opus_bytes': 4}))
    @patch('server.online.voiceprint._call_isv')
    def test_verify_routes_to_one_to_one(self, call_isv, _prepare_audio):
        call_isv.return_value = {'sid': 'sid-verify', 'data': {'score': 0.78}}

        response = self.client.post('/kfpt/api/voiceprint/groups/voiceprint_demo/recognize', data={
            'mode': 'verify',
            'feature_id': 'speaker_niu',
            'audio': (io.BytesIO(b'opus'), 'sample.opus-wb'),
        }, content_type='multipart/form-data')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['mode'], 'verify')
        call_isv.assert_called_once_with('searchScoreFea', {
            'group_id': 'voiceprint_demo',
            'feature_id': 'speaker_niu',
        }, lame_audio=b'lame')

    @patch('server.online.voiceprint._prepare_isv_audio', return_value=(b'lame', {'opus_bytes': 4}))
    @patch('server.online.voiceprint._call_isv')
    def test_identify_routes_to_one_to_many(self, call_isv, _prepare_audio):
        call_isv.return_value = {'sid': 'sid-search', 'data': {'scoreList': []}}

        response = self.client.post('/kfpt/api/voiceprint/groups/voiceprint_demo/recognize', data={
            'mode': 'identify',
            'top_k': '3',
            'audio': (io.BytesIO(b'opus'), 'sample.opus-wb'),
        }, content_type='multipart/form-data')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['mode'], 'identify')
        call_isv.assert_called_once_with('searchFea', {
            'group_id': 'voiceprint_demo',
            'top_k': 3,
        }, lame_audio=b'lame')

    @patch('server.online.voiceprint._call_isv')
    def test_invalid_group_id_is_rejected_before_upstream(self, call_isv):
        response = self.client.get('/kfpt/api/voiceprint/groups/not-valid!/features')
        self.assertEqual(response.status_code, 400)
        self.assertIn('groupId', response.get_json()['error'])
        call_isv.assert_not_called()

    def test_action_mapping_covers_full_documented_flow(self):
        self.assertEqual(set(ISV_ACTIONS), {
            'createGroup', 'createFeature', 'updateFeature', 'queryFeatureList',
            'searchScoreFea', 'searchFea', 'deleteFeature', 'deleteGroup',
        })


if __name__ == '__main__':
    unittest.main()
