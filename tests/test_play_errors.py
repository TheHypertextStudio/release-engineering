import io
import json
import unittest
from unittest import mock
from urllib.error import HTTPError

from studio import play


def refusal(status, body):
    return HTTPError('https://androidpublisher.googleapis.com/x', status, 'Forbidden', {}, io.BytesIO(body))


class PlayErrorTests(unittest.TestCase):
    def test_a_refused_call_names_googles_reason(self):
        body = json.dumps({'error': {'code': 403, 'message': 'The caller does not have permission',
                                     'errors': [{'reason': 'forbidden'}]}}).encode()
        client = play.Client(token='t')
        with mock.patch.object(play, 'urlopen', side_effect=refusal(403, body)):
            with self.assertRaises(play.PlayError) as raised:
                client.request('POST', '/androidpublisher/v3/applications/a/edits/1/bundles', upload=b'aab')
        self.assertEqual(raised.exception.status, 403)
        self.assertIn('The caller does not have permission (forbidden)', str(raised.exception))
        self.assertNotIn('Bearer', str(raised.exception))

    def test_a_body_without_details_still_reports_the_status(self):
        client = play.Client(token='t')
        with mock.patch.object(play, 'urlopen', side_effect=refusal(403, b'<html>')):
            with self.assertRaises(play.PlayError) as raised:
                client.request('POST', '/edits', {})
        self.assertIn('HTTP 403: no error details in the response', str(raised.exception))


if __name__ == '__main__':
    unittest.main()
