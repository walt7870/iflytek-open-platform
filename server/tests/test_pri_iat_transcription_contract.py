import importlib
import os
import sys
import unittest


SERVER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)


class PriIatModuleContractTest(unittest.TestCase):
    def test_module_exports_blueprint_and_socketio_initializer(self):
        module = importlib.import_module('private.pri_iat_transcription')

        self.assertTrue(hasattr(module, 'pri_iat_bp'))
        self.assertTrue(callable(getattr(module, 'init_pri_iat_socketio_events', None)))


if __name__ == '__main__':
    unittest.main()
