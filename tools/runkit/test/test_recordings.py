"""recordings_bad: a file beside the run that is missing, cut or empty is a reason; a good one is none."""
import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "lib"))
import runkit_experiment as E


class T(unittest.TestCase):
    def test_exit_code_is_the_answer(self):
        here = os.path.dirname(os.path.realpath(__file__))
        spec = lambda name: [{"name": "a file", "argv": ["test", "-s", "{run_dir}/" + name]}]
        self.assertEqual(E.recordings_bad(spec("test_recordings.py"), here, "x.log", here), [])
        self.assertIn("recording not met: a file: exit 1", E.recordings_bad(spec("no-such"), here, None, here)[0])
        self.assertIn("exit none", E.recordings_bad([{"name": "p", "argv": ["/no/such/program"]}], here, None, here)[0])
        self.assertEqual(E.recordings_bad(None, here, None, here), [])


if __name__ == "__main__":
    unittest.main()
