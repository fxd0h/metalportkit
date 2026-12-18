"""Unit tests for runkit_hazards with synthetic traces: every hazard class, a clean case, and not-checkable coverage.
Run: python3 -m unittest tools/runkit/test/test_hazards.py   (or python3 tools/runkit/test/test_hazards.py)"""
import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
import runkit_hazards as H


def E(kind, t, **kw):
    e = H.Event(kind=kind, t=t, **kw)
    e.validate()
    return e


def run(evs, **kw):
    return H.analyse(evs, **kw)


def cnt(r, h):
    return r["hazards"][h]["count"]


class Hazards(unittest.TestCase):
    def test_write_while_in_flight(self):
        r = run([E("resource_create", 0, res="T"), E("write", 1, res="T", wkind="upload", gen=1),
                 E("cb_encode", 2, cb="A", queue=0), E("read", 3, res="T", cb="A", program="P", gen=1),
                 E("cb_commit", 4, cb="A", queue=0),
                 E("write", 5, res="T", wkind="cpu_replace", gen=2),       # A not completed: hazard
                 E("cb_completed", 9, cb="A"),
                 E("write", 10, res="T", wkind="cpu_replace", gen=3)])     # A done: fine
        self.assertEqual(cnt(r, "WRITE_WHILE_IN_FLIGHT"), 1)
        ex = r["hazards"]["WRITE_WHILE_IN_FLIGHT"]["first"][0]
        self.assertEqual((ex["res"], ex["cb"], ex["program"], ex["t_ns"]), ("T", "A", "P", 5))
        self.assertIn("committed", ex["detail"])

    def test_clean_cpu_write_before_read(self):
        r = run([E("write", 1, res="T", wkind="upload", gen=1), E("read", 2, res="T", cb="A", gen=1),
                 E("cb_commit", 3, cb="A"), E("cb_completed", 4, cb="A")])
        self.assertEqual(sum(cnt(r, h) for h in H.HAZARDS), 0)

    def test_read_before_write_ordered(self):
        base = [E("cb_encode", 0, cb="W", queue=0), E("write", 1, res="T", wkind="gpu_detile", gen=1, cb="W"),
                E("cb_commit", 2, cb="W", queue=0), E("cb_encode", 3, cb="R", queue=1),
                E("read", 4, res="T", cb="R", program="P", gen=1), E("cb_commit", 5, cb="R", queue=1)]
        r = run(base)
        self.assertEqual(cnt(r, "READ_BEFORE_WRITE_ORDERED"), 1)      # other queue, nothing orders it
        # fence signalled after the write in W, waited before the read in R: ordered
        f = base[:2] + [E("fence_signal", 1.5, cb="W", obj="f", value=1)] + base[2:4] + [E("fence_wait", 3.5, cb="R", obj="f", value=1)] + base[4:]
        self.assertEqual(cnt(run(f), "READ_BEFORE_WRITE_ORDERED"), 0)
        # fence wait for a smaller value than signalled: not ordered
        f2 = [E("fence_wait", 3.5, cb="R", obj="f", value=0) if x.kind == "fence_wait" else x for x in f]
        self.assertEqual(cnt(run(f2), "READ_BEFORE_WRITE_ORDERED"), 1)
        # writer completed before the reader committed: ordered
        done = base[:3] + [E("cb_completed", 2.5, cb="W")] + base[3:]
        self.assertEqual(cnt(run(done), "READ_BEFORE_WRITE_ORDERED"), 0)

    def _ordering(self, wait_t, wait_v, wait_obj="f", signal_v=5):
        return run([E("cb_encode", 0, cb="W", queue=0), E("write", 1, res="T", wkind="gpu_copy", gen=1, cb="W"),
                    E("fence_signal", 1.5, cb="W", obj="f", value=signal_v), E("cb_commit", 2, cb="W", queue=0),
                    E("cb_encode", 3, cb="R", queue=1), E("read", 4, res="T", cb="R", program="P", gen=1),
                    E("fence_wait", wait_t, cb="R", obj=wait_obj, value=wait_v), E("cb_commit", 6, cb="R", queue=1)])

    def test_monotonic_event_wait_greater_than_signal_is_ordered(self):
        self.assertEqual(cnt(self._ordering(3.5, 9), "READ_BEFORE_WRITE_ORDERED"), 0)
        self.assertEqual(cnt(self._ordering(3.5, 5), "READ_BEFORE_WRITE_ORDERED"), 0)

    def test_monotonic_event_wait_less_than_signal_is_unordered(self):
        self.assertEqual(cnt(self._ordering(3.5, 4), "READ_BEFORE_WRITE_ORDERED"), 1)

    def test_wait_recorded_after_the_read_in_the_same_submission_is_ordered(self):
        self.assertEqual(cnt(self._ordering(5.5, 9), "READ_BEFORE_WRITE_ORDERED"), 0)

    def test_wait_on_a_different_event_is_unordered(self):
        self.assertEqual(cnt(self._ordering(3.5, 9, wait_obj="g"), "READ_BEFORE_WRITE_ORDERED"), 1)

    def test_same_cb_needs_barrier(self):
        w = [E("cb_encode", 0, cb="C", queue=0), E("write", 1, res="T", wkind="gpu_copy", gen=1, cb="C")]
        r = run(w + [E("read", 3, res="T", cb="C")])
        self.assertEqual(cnt(r, "READ_BEFORE_WRITE_ORDERED"), 1)
        r = run(w + [E("barrier", 2, cb="C", scope="textures"), E("read", 3, res="T", cb="C")])
        self.assertEqual(cnt(r, "READ_BEFORE_WRITE_ORDERED"), 0)
        r = run(w + [E("barrier", 2, cb="C", res=["U"]), E("read", 3, res="T", cb="C")])   # barrier names another resource
        self.assertEqual(cnt(r, "READ_BEFORE_WRITE_ORDERED"), 1)
        r = run(w + [E("read", 0.5, res="T", cb="C")])                                    # read before the write is not this hazard
        self.assertEqual(cnt(r, "READ_BEFORE_WRITE_ORDERED"), 0)

    def test_queue_order_option(self):
        ev = [E("write", 1, res="T", wkind="gpu_copy", gen=1, cb="W"), E("cb_commit", 2, cb="W", queue=0),
              E("read", 3, res="T", cb="R"), E("cb_commit", 4, cb="R", queue=0)]
        self.assertEqual(cnt(run(ev, queue_order="serial"), "READ_BEFORE_WRITE_ORDERED"), 0)
        self.assertEqual(cnt(run(ev, queue_order="none"), "READ_BEFORE_WRITE_ORDERED"), 1)

    def test_stale_read(self):
        r = run([E("write", 1, res="T", wkind="upload", gen=1), E("write", 2, res="T", wkind="upload", gen=2),
                 E("read", 3, res="T", cb="A", gen=1, program="P"), E("read", 4, res="T", cb="A", gen=2)])
        self.assertEqual(cnt(r, "STALE_READ"), 1)
        self.assertEqual(r["hazards"]["STALE_READ"]["top_programs"][0]["program"], "P")
        # producer's own probe verdict counts too
        r = run([E("read", 1, res="T", cb="A", bad="stale")])
        self.assertEqual(cnt(r, "STALE_READ"), 1)

    def test_not_resident(self):
        ev = [E("resource_create", 0, res="T"), E("resource_create", 0, res="H", resident=True),
              E("write", 0.5, res="T", wkind="upload", gen=1), E("write", 0.5, res="H", wkind="upload", gen=1),
              E("residency_add", 1, obj="S", res="T"), E("cb_encode", 2, cb="A", queue=0),
              E("read", 3, res="T", cb="A"), E("read", 3, res="H", cb="A"),
              E("cb_commit", 4, cb="A", queue=0)]
        r = run(ev + [E("residency_commit", 5, obj="S", queue=0)])    # committed after the CB: T not resident at commit
        self.assertEqual(cnt(r, "NOT_RESIDENT"), 1)
        self.assertEqual(r["hazards"]["NOT_RESIDENT"]["top_resources"][0]["res"], "T")   # H is heap resident
        early = [x for x in ev if x.kind != "cb_commit"] + [E("residency_commit", 3.5, obj="S", queue=0), E("cb_commit", 4, cb="A", queue=0)]
        self.assertEqual(cnt(run(early), "NOT_RESIDENT"), 0)
        # removed while a reader is in flight
        rm = early + [E("residency_remove", 5, obj="S", res="T"), E("residency_commit", 6, obj="S", queue=0)]
        self.assertEqual(cnt(run(rm), "NOT_RESIDENT"), 1)

    def test_table_updated_in_flight(self):
        ev = [E("table_bind", 1, table="AT", cb="A"), E("cb_commit", 2, cb="A"),
              E("table_update", 3, table="AT", slot=4, res="T"), E("cb_completed", 5, cb="A"),
              E("table_update", 6, table="AT", slot=4, res="T")]
        r = run(ev)
        self.assertEqual(cnt(r, "TABLE_UPDATED_IN_FLIGHT"), 1)
        self.assertEqual(r["hazards"]["TABLE_UPDATED_IN_FLIGHT"]["first"][0]["t_ns"], 3)

    def test_read_unwritten_and_probe_labels(self):
        r = run([E("resource_create", 0, res="T"), E("read", 1, res="T", cb="A"), E("read", 2, res="U", cb="A", bad="null"),
                 E("read", 3, res="V", cb="A", bad="blank")])
        self.assertEqual(cnt(r, "READ_UNWRITTEN"), 2)
        self.assertEqual(cnt(r, "PROBE_BAD_READ"), 1)

    def test_read_after_destroy(self):
        ev = [E("resource_create", 0, res="T"), E("write", 1, res="T", wkind="upload", gen=1), E("resource_destroy", 2, res="T"),
              E("read", 3, res="T", cb="A")]
        self.assertEqual(cnt(run(ev), "READ_AFTER_DESTROY"), 1)
        ev.insert(3, E("resource_create", 2.5, res="T"))   # created again: not a hazard
        self.assertEqual(cnt(run(ev), "READ_AFTER_DESTROY"), 0)

    def test_too_few_reads_is_na_not_zero(self):
        evs = [E("resource_create", 0, res="T"), E("write", 1, res="T", wkind="upload", gen=1), E("cb_encode", 2, cb="A", queue=0),
               E("read", 3, res="T", cb="A", program="P", gen=1), E("cb_commit", 4, cb="A", queue=0), E("cb_completed", 9, cb="A")]
        r = run(evs, min_reads=5)
        for h in ("STALE_READ", "READ_UNWRITTEN", "PROBE_BAD_READ"):   # the classes this trace can check at all
            self.assertTrue(r["hazards"][h]["coverage"].startswith("n/a (reads=1"), h)
        txt = H.to_text(r)
        self.assertIn("READ_UNWRITTEN             n/a (reads=1", txt)
        self.assertNotIn("READ_UNWRITTEN             count=0", txt)
        self.assertEqual(run(evs, min_reads=1)["hazards"]["READ_UNWRITTEN"]["coverage"], "checked")   # enough reads: a real count

    def test_kept_destroy_is_not_a_destroy(self):
        ev = lambda reason: [E("resource_create", 0, res="T"), E("write", 1, res="T", wkind="upload", gen=1),
                             E("resource_destroy", 2, res="T", reason=reason), E("read", 3, res="T", cb="A", gen=1),
                             E("cb_commit", 4, cb="A"), E("cb_completed", 5, cb="A")]
        self.assertEqual(cnt(run(ev("destroyed")), "READ_AFTER_DESTROY"), 1)
        for kept in ("kept", "evicted", "pooled"):
            self.assertEqual(cnt(run(ev(kept)), "READ_AFTER_DESTROY"), 0, kept)
            self.assertEqual(cnt(run(ev(kept)), "STALE_READ"), 0, kept)   # the generation survives a kept destroy

    def test_residency_attach_and_use_scope_a_set(self):
        base = [E("resource_create", 0, res="T"), E("residency_add", 1, obj="S", res="T"), E("residency_commit", 2, obj="S", queue=None),
                E("cb_encode", 3, cb="A", queue=1), E("read", 4, res="T", cb="A", gen=None), E("cb_commit", 5, cb="A", queue=1),
                E("cb_completed", 6, cb="A")]
        self.assertEqual(cnt(run(base), "NOT_RESIDENT"), 0)                       # unscoped set: visible everywhere (old rule)
        att = lambda q: base[:3] + [E("residency_attach", 2.5, obj="S", queue=q)] + base[3:]
        self.assertEqual(cnt(run(att(1)), "NOT_RESIDENT"), 0)                     # attached to the CB's queue
        self.assertEqual(cnt(run(att(2)), "NOT_RESIDENT"), 1)                     # attached to another queue only
        used = att(2)[:5] + [E("residency_use", 3.5, obj="S", cb="A")] + att(2)[5:]
        self.assertEqual(cnt(run(used), "NOT_RESIDENT"), 0)                       # ... but this CB uses it

    def test_gpu_compute_and_render_writes_need_ordering(self):
        for wk in ("gpu_compute", "gpu_render"):
            r = run([E("cb_encode", 0, cb="W", queue=0), E("write", 1, res="T", wkind=wk, gen=1, cb="W"), E("cb_commit", 2, cb="W", queue=0),
                     E("cb_encode", 3, cb="R", queue=1), E("read", 4, res="T", cb="R", gen=1), E("cb_commit", 5, cb="R", queue=1)])
            self.assertEqual(cnt(r, "READ_BEFORE_WRITE_ORDERED"), 1, wk)

    def test_coverage_line_names_its_inputs(self):
        r = run([E("resource_create", 0, res="T"), E("write", 1, res="T", wkind="upload", gen=1), E("cb_encode", 2, cb="A", queue=0),
                 E("read", 3, res="T", cb="A", gen=1), E("cb_commit", 4, cb="A", queue=0), E("cb_completed", 5, cb="A")])
        d = r["hazards"]["WRITE_WHILE_IN_FLIGHT"]
        self.assertEqual(d["inputs"], {"read": 1, "write_cpu": 1, "cb_completed": 1})
        self.assertIn("count=0 resources=0  checked with 3 inputs (read=1 write_cpu=1 cb_completed=1)", H.to_text(r))

    def test_not_checkable_is_not_zero(self):
        r = run([E("write", 1, res="T", wkind="upload", gen=1), E("read", 2, res="T", cb="A", gen=1)])
        self.assertTrue(r["hazards"]["WRITE_WHILE_IN_FLIGHT"]["coverage"].startswith("NOT CHECKABLE"))
        self.assertTrue(r["hazards"]["NOT_RESIDENT"]["coverage"].startswith("NOT CHECKABLE"))
        self.assertTrue(r["hazards"]["READ_BEFORE_WRITE_ORDERED"]["coverage"].startswith("NOT CHECKABLE"))
        self.assertEqual(r["hazards"]["STALE_READ"]["coverage"], "checked")
        self.assertIn("NOT CHECKABLE", H.to_text(r))

    # ---- upload_decided / backing / GPU_OVERWRITE_IN_FLIGHT (synthetic traces, positive and negative) ----
    def _notice(self, decision, read_gen=1, extra=()):
        ev = [E("write", 1, res="T", wkind="upload", gen=1), E("write", 2, res="T", wkind="cpu_replace", gen=2)]
        if decision:
            ev.append(E("upload_decided", 3, res="T", gen=2, decision=decision))
        elif decision is None:
            ev.append(E("upload_decided", 3, res="U", gen=1, decision="uploaded"))   # the emitter exists, but not for T
        return run(ev + list(extra) + [E("read", 4, res="T", cb="A", gen=read_gen, program="P")])

    def test_stale_read_needs_a_kept_or_deferred_decision(self):
        for d in ("kept_old_copy", "deferred"):
            r = self._notice(d)
            self.assertEqual(cnt(r, "STALE_READ"), 1, d)
            self.assertEqual(cnt(r, "NO_UPLOAD_DECISION"), 0, d)
            self.assertIn(d, r["hazards"]["STALE_READ"]["first"][0]["detail"])
        for d in ("uploaded", "skipped_unchanged"):   # skipped on purpose / uploaded: the copy is right even though the read gen lags
            r = self._notice(d)
            self.assertEqual((cnt(r, "STALE_READ"), cnt(r, "NO_UPLOAD_DECISION")), (0, 0), d)
            self.assertEqual(r["hazards"]["STALE_READ"]["coverage"], "checked")

    def test_kept_notice_is_repaired_by_a_later_upload(self):
        r = self._notice("kept_old_copy", extra=[E("write", 3.5, res="T", wkind="cpu_replace", gen=3), E("upload_decided", 3.6, res="T", gen=3, decision="uploaded")])
        self.assertEqual(cnt(r, "STALE_READ"), 0)
        r = self._notice("deferred", read_gen=3, extra=[E("write", 3.5, res="T", wkind="gpu_copy", gen=3, cb="W")])   # a GPU upload of newer content
        self.assertEqual(cnt(r, "STALE_READ"), 0)

    def test_recreate_forgets_notices_of_the_old_object(self):
        r = self._notice(None, extra=[E("resource_create", 3.5, res="T")])
        self.assertEqual((cnt(r, "STALE_READ"), cnt(r, "NO_UPLOAD_DECISION")), (0, 0))

    def test_no_upload_decision_is_its_own_class(self):
        r = self._notice(None)
        self.assertEqual((cnt(r, "STALE_READ"), cnt(r, "NO_UPLOAD_DECISION")), (0, 1))
        self.assertTrue(r["hazards"]["NO_UPLOAD_DECISION"]["coverage"].startswith("checked"))
        self.assertEqual(r["info"]["notices_undecided"], 1)
        # a read that is not behind the notice (gen 2) is fine
        self.assertEqual(cnt(self._notice(None, read_gen=2), "NO_UPLOAD_DECISION"), 0)

    def test_decision_covers_older_notices(self):
        ev = [E("write", 1, res="T", wkind="cpu_replace", gen=1), E("write", 2, res="T", wkind="cpu_replace", gen=2),
              E("write", 3, res="T", wkind="cpu_replace", gen=3), E("upload_decided", 4, res="T", gen=3, decision="skipped_unchanged"),
              E("read", 5, res="T", cb="A", gen=0)]
        r = run(ev)
        self.assertEqual((r["info"]["write_notices"], r["info"]["notices_decided"], r["info"]["notices_undecided"]), (3, 3, 0))
        self.assertEqual((cnt(r, "STALE_READ"), cnt(r, "NO_UPLOAD_DECISION")), (0, 0))

    def test_missing_emitter_shows_up_not_hides(self):
        ev = [E("write", 1, res="T", wkind="cpu_replace", gen=1), E("read", 2, res="T", cb="A", gen=0)]
        r = run(ev)
        self.assertTrue(r["hazards"]["NO_UPLOAD_DECISION"]["coverage"].startswith("NOT CHECKABLE (no upload_decided"))
        self.assertIn("caveat: no upload_decided events", r["hazards"]["STALE_READ"]["coverage"])
        self.assertEqual(cnt(r, "STALE_READ"), 1)   # old generation model, with the caveat

    def test_backing_copied_cpu_replace_is_info_not_hazard(self):
        def tr(backing, wkind="cpu_replace"):
            return run([E("resource_create", 0, res="T", backing=backing), E("write", 1, res="T", wkind="upload", gen=1),
                        E("cb_encode", 2, cb="A", queue=0), E("read", 3, res="T", cb="A", gen=1), E("cb_commit", 4, cb="A", queue=0),
                        E("write", 5, res="T", wkind=wkind, gen=2), E("cb_completed", 9, cb="A")])
        self.assertEqual(cnt(tr("shared"), "WRITE_WHILE_IN_FLIGHT"), 1)
        self.assertEqual(cnt(tr(None), "WRITE_WHILE_IN_FLIGHT"), 1)               # unspecified = shared
        r = tr("copied")
        self.assertEqual(cnt(r, "WRITE_WHILE_IN_FLIGHT"), 0)
        self.assertEqual(r["info"]["source_write_during_use"], 1)
        self.assertEqual(r["hazards"]["WRITE_WHILE_IN_FLIGHT"]["coverage"], "checked")
        self.assertEqual(cnt(tr("copied", "upload"), "WRITE_WHILE_IN_FLIGHT"), 1)   # an upload into the resource itself still is
        self.assertIn("caveat: no resource_create carries a backing", tr(None)["hazards"]["WRITE_WHILE_IN_FLIGHT"]["coverage"])
        with self.assertRaises(ValueError):
            E("resource_create", 0, res="T", backing="mapped")

    def _overwrite(self, wait=False, wq=1, reader_done=None, sig_queue=0, wait_value=1):
        ev = [E("cb_encode", 0, cb="R", queue=0), E("read", 1, res="T", cb="R", program="P", gen=1), E("cb_commit", 2, cb="R", queue=0),
              E("event_signal", 2.5, cb="R", obj="e", value=1, queue=sig_queue),
              E("cb_encode", 3, cb="W", queue=wq), E("write", 4, res="T", wkind="gpu_copy", gen=2, cb="W")]
        if wait:
            ev.append(E("event_wait", 4.5, cb="W", obj="e", value=wait_value, queue=wq))
        ev.append(E("cb_commit", 5, cb="W", queue=wq))
        ev.append(E("cb_completed", 9 if reader_done is None else reader_done, cb="R", queue=0))
        return run(ev)

    def test_gpu_overwrite_in_flight(self):
        r = self._overwrite()
        self.assertEqual(cnt(r, "GPU_OVERWRITE_IN_FLIGHT"), 1)
        ex = r["hazards"]["GPU_OVERWRITE_IN_FLIGHT"]["first"][0]
        self.assertEqual((ex["res"], ex["cb"], ex["writer_cb"]), ("T", "R", "W"))
        self.assertTrue(r["hazards"]["GPU_OVERWRITE_IN_FLIGHT"]["coverage"].startswith("checked"))
        self.assertEqual(r["hazards"]["GPU_OVERWRITE_IN_FLIGHT"]["inputs"]["write_gpu_copy"], 1)

    def test_gpu_overwrite_negatives(self):
        self.assertEqual(cnt(self._overwrite(wait=True), "GPU_OVERWRITE_IN_FLIGHT"), 0)             # W waits for R's event
        self.assertEqual(cnt(self._overwrite(reader_done=4.5), "GPU_OVERWRITE_IN_FLIGHT"), 0)        # R completed before W started
        r = self._overwrite(wq=0)                                                                    # same queue: queue order
        self.assertEqual(cnt(r, "GPU_OVERWRITE_IN_FLIGHT"), 0)
        self.assertEqual(r["info"]["gpu_overwrite_same_queue"], 1)
        self.assertEqual(cnt(self._overwrite(wait=True, wait_value=0), "GPU_OVERWRITE_IN_FLIGHT"), 1)   # the signalled value is above the waited one: not met

    def test_gpu_overwrite_not_checkable_without_inputs(self):
        r = run([E("cb_encode", 0, cb="R", queue=0), E("read", 1, res="T", cb="R"), E("cb_commit", 2, cb="R", queue=0)])
        self.assertTrue(r["hazards"]["GPU_OVERWRITE_IN_FLIGHT"]["coverage"].startswith("NOT CHECKABLE"))
        r = run([E("cb_encode", 0, cb="R"), E("read", 1, res="T", cb="R"), E("cb_encode", 3, cb="W"), E("write", 4, res="T", wkind="gpu_copy", gen=2, cb="W"),
                 E("cb_commit", 5, cb="W")])
        self.assertIn("no command buffer carries a queue id", r["hazards"]["GPU_OVERWRITE_IN_FLIGHT"]["coverage"])
        self.assertEqual(cnt(r, "GPU_OVERWRITE_IN_FLIGHT"), 0)
        self.assertIn("GPU_OVERWRITE_IN_FLIGHT    NOT CHECKABLE", H.to_text(r))

    def test_text_names_the_new_classes_and_info(self):
        t = H.to_text(self._overwrite())
        self.assertIn("GPU_OVERWRITE_IN_FLIGHT    count=1", t)
        self.assertIn("NO_UPLOAD_DECISION         NOT CHECKABLE", t)
        self.assertIn("info (counted, not hazards): gpu_copy_writes=1 gpu_overwrite_pairs_checked=1", t)

    def test_schema_validation_and_jsonl(self):
        with self.assertRaises(ValueError):
            H.event_from_dict(dict(kind="write", res="T", wkind="bogus", gen=1))
        with self.assertRaises(ValueError):
            H.event_from_dict(dict(kind="write", res="T", wkind="gpu_copy", gen=1))   # gpu write needs cb
        import json, tempfile
        d = tempfile.mkdtemp(dir=os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scratch")) if os.path.isdir(
            os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scratch")) else tempfile.mkdtemp()
        p = os.path.join(d, "events.jsonl")
        with open(p, "w") as f:
            f.write(json.dumps(dict(kind="write", t=1, res="T", wkind="upload", gen=1)) + "\n")
            f.write(json.dumps(dict(kind="read", t=2, res="T", cb="A", gen=1, **{"pass": 3})) + "\n")
            f.write("{not json\n")
        r = run(H.jsonl_events(d))
        self.assertEqual((r["events"], r["schema_errors"]), (2, 1))


if __name__ == "__main__":
    unittest.main()
