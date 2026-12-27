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

    def test_a_recorder_killed_in_the_middle(self):
        """The real fault: the recorder dies under SIGKILL, its file is there and not whole."""
        import signal, subprocess, tempfile
        root = os.environ.get("MPK_RUNKIT_TEST_DIR") or os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "scratch")
        os.makedirs(root, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root) as d:
            code = "import sys, time\nf = open(sys.argv[1], 'w', buffering=1)\nfor i in range(int(sys.argv[2])): f.write('row %d\\n' % i); time.sleep(0.02)\nf.write('END\\n')"
            spec = [{"name": "rows", "argv": ["sh", "-c", "tail -1 \"$1\" | grep -qx END", "_", "{run_dir}/rows"]}]
            p = subprocess.Popen([sys.executable, "-c", code, d + "/rows", "1000"])
            while not os.path.exists(d + "/rows") or os.path.getsize(d + "/rows") < 40:
                self.assertIsNone(p.poll())
            os.kill(p.pid, signal.SIGKILL)
            p.wait()
            self.assertIn("recording not met: rows", E.recordings_bad(spec, d, None, d)[0])
            subprocess.run([sys.executable, "-c", code, d + "/rows", "3"], check=True)
            self.assertEqual(E.recordings_bad(spec, d, None, d), [])


if __name__ == "__main__":
    unittest.main()
