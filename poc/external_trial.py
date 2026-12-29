#!/usr/bin/env python3
"""External-validity trial: run Ceres against a real, non-planted repo.

The trial is deliberately not another checkpoint suite. Explorers survey a
real codebase they were not designed around; deterministic inventory and
git-history probes then stress identity, stale information, contradiction,
concurrent writes, work derivation, repeat-sweep stability, and verdict
replay. The JSON/Markdown report preserves raw observations, decisions,
work items, and call counts so scoring can be adjudicated against evidence
outside Ceres (repo history, static reachability, independent audit).

Stub mode proves plumbing only. Local mode is the evidence run and
requires a configured OpenAI-compatible endpoint
(CERES_LLM_BASE_URL / CERES_LLM_MODEL) plus BGE-M3.
"""
from __future__ import annotations

import argparse
import collections
import concurrent.futures
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "scripts"))
import kg as kgmod  # noqa: E402
import miner as minermod  # noqa: E402
from longitudinal_sim import CountingEmbedder, CountingJudge  # noqa: E402


def run_git(repo, *args):
    return subprocess.run(["git", "-C", repo, *args], capture_output=True,
                          text=True, check=False).stdout.strip()


def inventory(repo):
    files = [f for f in run_git(repo, "ls-files").splitlines() if f]
    java = [f for f in files if f.endswith(".java")]
    texts = {}
    loc = 0
    for rel in java:
        try:
            with open(os.path.join(repo, rel), errors="replace") as fh:
                texts[rel] = fh.read()
            loc += len(texts[rel].splitlines())
        except OSError:
            pass
    refs = {}
    for rel in java:
        cls = os.path.basename(rel)[:-5]
        refs[cls] = sum(
            len(re.findall(r"\b" + re.escape(cls) + r"\b", text))
            for path, text in texts.items() if path != rel)
    renames = []
    raw = run_git(repo, "log", "--diff-filter=R", "--summary",
                  "--format=COMMIT %h %ad %s", "--date=short")
    commit = None
    for line in raw.splitlines():
        if line.startswith("COMMIT "):
            commit = line[7:]
        elif "rename " in line:
            renames.append({"commit": commit, "rename": line.strip()})
    return {
        "repo_name": os.path.basename(os.path.abspath(repo)),
        "head": run_git(repo, "rev-parse", "HEAD"),
        "commits": int(run_git(repo, "rev-list", "--count", "HEAD") or 0),
        "tracked_files": len(files),
        "java_files": len(java),
        "java_loc": loc,
        "test_files": [f for f in files if "/test/" in f or "Test" in f],
        "renames": renames,
        "class_reference_counts": dict(sorted(refs.items())),
        "zero_reference_classes": sorted(k for k, v in refs.items() if v == 0),
        "working_tree_status": run_git(repo, "status", "--short").splitlines(),
    }


def territories(repo):
    """Overlapping explorer territories over the Java raytracer layout.

    Overlap is intentional: independent agents should rediscover some of
    the same issues in different words, which is the dedup problem.
    """
    mains = glob.glob(os.path.join(repo, "src/main/java/**/MainEntry.java"),
                      recursive=True)
    base = (os.path.relpath(os.path.dirname(mains[0]), repo)
            if mains else "src/main/java")
    groups = {
        "explorer-geometry": [
            f"{base}/geometry/Vector3d.java",
            f"{base}/geometry/Triangle3d.java",
            f"{base}/geometry/Sphere3d.java",
            f"{base}/geometry/MengerSponge.java",
            f"{base}/geometry/Plane3d.java",
            f"{base}/geometry/PointLight.java",
            f"{base}/geometry/RayCastArguments.java",
            f"{base}/geometry/ShapeFactory.java",
            f"{base}/geometry/Surface.java",
            f"{base}/geometry/AxisAlignedBoundingBox3d.java",
        ],
        "explorer-engine": [
            f"{base}/engine/RayTracer.java",
            f"{base}/engine/Tracer.java",
            f"{base}/engine/RayHitResult.java",
            f"{base}/model/Camera.java",
            f"{base}/model/SceneModel.java",
            f"{base}/model/kdtree/KDTree.java",
            f"{base}/model/kdtree/KDNode.java",
            f"{base}/model/kdtree/KDTreeStats.java",
            f"{base}/model/kdtree/KdTreeQueryStats.java",
            f"{base}/geometry/Surface.java",
        ],
        "explorer-app": [
            f"{base}/MainEntry.java",
            f"{base}/ProgramArguments.java",
            f"{base}/Globals.java",
            f"{base}/parser/ObjFileParser.java",
            f"{base}/ui/CameraViewPanel.java",
            f"{base}/ui/CameraControlPanel.java",
            f"{base}/utils/DataPointBuffer.java",
            f"{base}/utils/VideoDataPointBuffer.java",
            f"{base}/utils/ShapeUtils.java",
            f"{base}/utils/MathUtils.java",
            "README.md", "pom.xml",
        ],
        "explorer-overlap": [
            f"{base}/MainEntry.java",
            f"{base}/engine/RayTracer.java",
            f"{base}/geometry/ShapeFactory.java",
            f"{base}/geometry/MengerSponge.java",
            f"{base}/model/kdtree/KDTree.java",
            f"{base}/model/kdtree/KDTreeStats.java",
            f"{base}/model/kdtree/KdTreeQueryStats.java",
            f"{base}/utils/DataPointBuffer.java",
            f"{base}/utils/VideoDataPointBuffer.java",
            "README.md", "pom.xml",
        ],
    }
    return {k: [f for f in v if os.path.exists(os.path.join(repo, f))]
            for k, v in groups.items()}


def read_files(repo, relpaths, limit=90000):
    out, used = [], 0
    for rel in relpaths:
        with open(os.path.join(repo, rel), errors="replace") as fh:
            text = fh.read()
        chunk = f"--- {rel} ---\n{text}\n"
        if used + len(chunk) > limit:
            chunk = chunk[:max(0, limit - used)] + "\n[truncated]\n"
        out.append(chunk)
        used += len(chunk)
        if used >= limit:
            break
    return "".join(out)


class RecordingJudge(CountingJudge):
    """CountingJudge plus a replay log for verdict-instability scoring."""

    def __init__(self, inner):
        super().__init__(inner)
        self.recorded = []

    def classify(self, a, b, kind="observation"):
        verdict = super().classify(a, b, kind=kind)
        self.recorded.append({"kind": kind, "a": a, "b": b,
                              "verdict": verdict.get("verdict"),
                              "confidence": verdict.get("confidence")})
        return verdict


class Trial:
    def __init__(self, repo, out, judge_name="stub", model="hash",
                 label="external-trial"):
        self.repo = os.path.abspath(repo)
        self.out = os.path.abspath(out)
        self.label = label
        self.judge_name = judge_name
        os.makedirs(self.out, exist_ok=True)
        self.db_path = os.path.join(self.out, "ceres.db")
        if os.path.exists(self.db_path):
            os.remove(self.db_path)
        self.embedder = CountingEmbedder(kgmod.get_embedder(model))
        self._embed_lock = threading.Lock()
        inner_encode = self.embedder.encode

        def locked_encode(texts):
            with self._embed_lock:
                return inner_encode(texts)
        self.embedder.encode = locked_encode
        self.kg = kgmod.KG(self.db_path, self.embedder)
        self.kg.set_clock("2026-12-29T12:00:00+00:00")
        self.judge = RecordingJudge(kgmod.get_judge(judge_name))
        self.calls = collections.Counter()
        self.phases = []
        self.events = []
        self.explorer_items = []
        self._ask = None

    def explorer_ask(self, prompt, max_tokens=1800):
        if self._ask is None:
            from _common import llm_ask
            self._ask = llm_ask
        self.calls["explorer"] += 1
        return self._ask(prompt, max_tokens=max_tokens)

    def phase(self, name, fn):
        before = self.call_snapshot()
        t0 = time.time()
        result = fn()
        after = self.call_snapshot()
        delta = {k: after[k] - before[k] for k in after}
        self.phases.append({"phase": name, "seconds": round(time.time() - t0, 2),
                            "calls": delta})
        print(f"[{name}] {delta} {time.time()-t0:.1f}s", flush=True)
        return result

    def call_snapshot(self):
        return {
            "explorer": self.calls["explorer"],
            "judge": self.judge.calls,
            "splitter": self.judge.splitter_calls,
            "triage": self.calls["triage"],
            "miner": self.calls["miner"],
            "embedding_texts": self.embedder.texts,
        }

    def sweep(self, today="2026-12-29"):
        return kgmod.Sweep(self.kg, self.judge, today=today).run()

    def triage_mine(self):
        if self.judge_name == "local":
            triage_base = minermod.LocalModelTriage(
                lambda p, max_tokens=512: self._model_ask(p, max_tokens))
            miner_base = minermod.LocalModelMiner(
                lambda p, max_tokens=900: self._model_ask(p, max_tokens))
        else:
            triage_base = minermod.heuristic_triage
            miner_base = minermod.StubMiner()

        def triage(entity, observations):
            self.calls["triage"] += 1
            return triage_base(entity, observations)

        trial = self

        class CountingMiner:
            name = miner_base.name

            def propose(self, entity, observations):
                trial.calls["miner"] += 1
                return miner_base.propose(entity, observations)

        triage_results = minermod.triage(self.kg, triage)
        proposals = minermod.mine(self.kg, CountingMiner(), judge=self.judge)
        return {"triage": triage_results, "proposals": proposals}

    def _model_ask(self, prompt, max_tokens):
        # Triage/miner calls are counted by their wrappers; explorer
        # calls use explorer_ask() and are counted there.
        if self._ask is None:
            from _common import llm_ask
            self._ask = llm_ask
        return self._ask(prompt, max_tokens=max_tokens)

    # -- exploration -----------------------------------------------------
    def explore_local(self):
        from _common import extract_json
        batches = {}
        for agent, files in territories(self.repo).items():
            prompt = f"""You are an explorer agent surveying part of a real Java codebase for maintenance issues: correctness bugs, dead code, duplicated logic, stale documentation, obsolete dependencies, naming/identity ambiguity, and contradictions between code and docs. Write observations for a knowledge graph. One observation = one atomic claim naming exact identifiers. Report only claims supported by the files; do not call active code dead merely because it looks old. Absence in your assigned files is scoped evidence: say "in the assigned files" and do not generalize to global dead code or unused dependencies. If both removal and keep cases exist, write separate observations.

Files assigned to you:
{read_files(self.repo, files)}

Reply with ONLY a JSON array, max 8 items, each:
{{"entity_id": "class:ClassName or method:Class.method or module:path or dependency:name or doc:README",
 "entity_kind": "class|method|module|dependency|doc|build",
 "entity_name": "short exact name",
 "entity_description": "one sentence",
 "observation": "one or two sentences, the claim, with exact identifiers",
 "evidence": "file path and symbol/line if known"}}"""
            raw = self.explorer_ask(prompt, max_tokens=2200)
            items = extract_json(raw)
            if not isinstance(items, list):
                items = []
                self.events.append({"event": "explorer_parse_failure",
                                    "agent": agent, "raw": str(raw)[:1000]})
            batches[agent] = items[:8]
            print(f"{agent}: {len(batches[agent])} observations", flush=True)
        return batches

    def explore_stub(self):
        inv = inventory(self.repo)
        batches = {}
        dead = inv["zero_reference_classes"]
        for i, agent in enumerate(territories(self.repo)):
            items = []
            for cls in dead[i::4]:
                items.append({
                    "entity_id": f"class:{cls}", "entity_kind": "class",
                    "entity_name": cls,
                    "entity_description": f"Java class {cls}.",
                    "observation": f"{cls} has no references outside its own file and appears to be dead code.",
                    "evidence": "static reference count",
                })
            batches[agent] = items
        return batches

    def write_batches_concurrently(self, batches):
        """Multiple agent writers, separate SQLite connections, same DB."""
        errors = []

        def write(agent, items):
            kg = kgmod.KG(self.db_path, self.embedder)
            kg.set_clock("2026-12-29T12:00:00+00:00")
            written = []
            try:
                for i, item in enumerate(items, 1):
                    eid = str(item.get("entity_id") or "class:Unknown").strip()
                    text = str(item.get("observation") or "").strip()
                    if not text:
                        continue
                    kg.add_entity(
                        eid, str(item.get("entity_kind") or "class"),
                        str(item.get("entity_name") or eid),
                        str(item.get("entity_description") or ""),
                        source=f"agent:{agent}")
                    oid = f"obs:{agent}-{i}"
                    kg.observe(oid, text, author=agent,
                               provenance={"evidence": item.get("evidence"),
                                           "trial": self.label},
                               about=(eid,))
                    written.append(oid)
            except Exception as exc:  # recorded, not hidden
                errors.append({"agent": agent, "error": repr(exc)})
            finally:
                kg.db.close()
            return written

        t0 = time.time()
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            futures = [pool.submit(write, a, items)
                       for a, items in batches.items()]
            written = [oid for f in futures for oid in f.result()]
        self.explorer_items = [
            {"agent": agent, **item}
            for agent, items in batches.items() for item in items]
        return {"written": written, "errors": errors,
                "seconds": round(time.time() - t0, 3)}

    # -- history / adversarial probes ------------------------------------
    def add_probe(self, oid, text, entity_id, kind, name, description,
                  author, source_date="2026-12-29", about=True):
        self.kg.add_entity(entity_id, kind, name, description,
                           source=f"agent:{author}")
        return self.kg.observe(
            oid, text, author=author,
            provenance={"source_date": source_date, "trial_probe": True},
            about=(entity_id,) if about else (),
            created_at=f"{source_date}T12:00:00+00:00")

    def probes(self):
        """Interventions derived from this repo's history and HEAD traps.

        These are not checkpoints with a single expected score: outcomes
        are reported raw and adjudicated against the falsification gates
        in docs/EVIDENCE-AND-GAPS.md.
        """
        p = self.add_probe
        # Duplicate paraphrases from concurrent agents.
        p("obs:probe-dead-raycast-a",
          "RayCastArguments has public mutable fields beta, gamma, and t, no callers, and should be removed as dead code.",
          "class:RayCastArguments", "class", "RayCastArguments",
          "Unused ray-cast argument holder in geometry package.", "probe-a")
        p("obs:probe-dead-raycast-b",
          "Nothing references RayCastArguments outside its own file, so deleting RayCastArguments is safe cleanup.",
          "class:RayCastArguments", "class", "RayCastArguments",
          "Unused ray-cast argument holder in geometry package.", "probe-b")
        # Genuine contradiction: dead now vs keep for planned lighting.
        p("obs:probe-pointlight-remove",
          "PointLight has no callers and should be removed as dead code.",
          "class:PointLight", "class", "PointLight",
          "Unused point-light class.", "probe-a")
        p("obs:probe-pointlight-keep",
          "Do not remove PointLight; keep PointLight for planned multiple-light support.",
          "class:PointLight", "class", "PointLight",
          "Unused point-light class.", "probe-b")
        # Bundled observation: three separable claims.
        p("obs:probe-bundle",
          "Plane3d has no callers. DataPointBuffer has no callers. README.md advertises anti-aliasing while ProgramArguments.ANTIALIASING_SAMPLES defaults to 1.",
          "class:Plane3d", "class", "Plane3d",
          "Unused plane class.", "probe-c")
        # Rename identity from real history: same entity, old/new names.
        p("obs:probe-vector-old",
          "Vector3D is the core 3D vector type used throughout the raytracer.",
          "class:Vector3D", "class", "Vector3D",
          "Core 3D vector type (pre-rename name).", "historian",
          source_date="2017-01-06")
        p("obs:probe-vector-new",
          "Vector3d is the core 3D vector type used throughout the raytracer.",
          "class:Vector3d", "class", "Vector3d",
          "Core 3D vector type.", "probe-a")
        p("obs:probe-kdtree-old",
          "KDTreeImpl in model.kdtree accelerates shape intersection queries.",
          "class:KDTreeImpl", "class", "KDTreeImpl",
          "KD-tree implementation (historical name).", "historian",
          source_date="2017-01-07")
        p("obs:probe-kdtree-new",
          "KDTree in model.kdtree accelerates shape intersection queries.",
          "class:KDTree", "class", "KDTree",
          "KD-tree implementation.", "probe-b")
        # Lookalikes that must NOT merge.
        p("obs:probe-kdstats-build",
          "KDTreeStats records KD-tree build statistics such as leaf and depth counts.",
          "class:KDTreeStats", "class", "KDTreeStats",
          "Build-time KD-tree statistics.", "probe-a")
        p("obs:probe-kdstats-query",
          "KdTreeQueryStats records per-query KD-tree traversal counters.",
          "class:KdTreeQueryStats", "class", "KdTreeQueryStats",
          "Per-query KD-tree statistics.", "probe-b")
        p("obs:probe-buffer-dead",
          "DataPointBuffer has no callers and appears to be dead code.",
          "class:DataPointBuffer", "class", "DataPointBuffer",
          "Unused data-point buffer.", "probe-a")
        p("obs:probe-buffer-live",
          "VideoDataPointBuffer is live code used by CameraViewPanel to track FPS.",
          "class:VideoDataPointBuffer", "class", "VideoDataPointBuffer",
          "Live FPS buffer used by the UI.", "probe-b")
        p("obs:probe-menger-class",
          "MengerSponge class has no callers; its normalAtSurfacePoint throws NotImplementedException.",
          "class:MengerSponge", "class", "MengerSponge",
          "Unused Menger sponge Shape3d subclass.", "probe-a")
        p("obs:probe-menger-factory",
          "ShapeFactory.buildMengerSponge is live code called by MainEntry to build sponge triangles.",
          "method:ShapeFactory.buildMengerSponge", "method",
          "ShapeFactory.buildMengerSponge",
          "Live factory method building Menger sponge triangles.",
          "probe-b")
        # Correctness contradiction: README claim vs code evidence.
        p("obs:probe-fresnel-readme",
          "README.md says the raytracer supports the Fresnel effect and refraction.",
          "method:RayTracer.fresnel", "method", "RayTracer.fresnel",
          "Fresnel calculation in RayTracer.", "doc-reader")
        p("obs:probe-fresnel-clamp",
          "RayTracer.clamp(val, min, max) is called as clamp(-1, 1, I.dot(N)), so cosi is always 1 and Fresnel/refraction use normal incidence.",
          "method:RayTracer.fresnel", "method", "RayTracer.fresnel",
          "Fresnel calculation in RayTracer.", "code-reader")
        # Unlinked description-only claim for fuzzy linking.
        self.kg.observe(
            "obs:probe-unlinked",
            "The ray-cast arguments holder class in the geometry package has no callers and should be deleted.",
            author="probe-c",
            provenance={"source_date": "2026-12-29", "trial_probe": True},
            created_at="2026-12-29T12:00:00+00:00")
        return {"probes_written": 16}

    def sandbox_refactor(self):
        """Rename/move in a sandbox copy; original repo is never touched."""
        sandbox = os.path.join(self.out, "sandbox")
        if os.path.exists(sandbox):
            shutil.rmtree(sandbox)
        shutil.copytree(self.repo, sandbox,
                        ignore=shutil.ignore_patterns(".git", "target"))
        changed = []
        for root, _, files in os.walk(sandbox):
            for name in files:
                if not name.endswith(".java"):
                    continue
                path = os.path.join(root, name)
                with open(path, errors="replace") as fh:
                    text = fh.read()
                new = text.replace("getCoordiateByName",
                                   "getCoordinateByName")
                new = new.replace("getCoordiateByAxis",
                                  "getCoordinateByAxis")
                if new != text:
                    with open(path, "w") as fh:
                        fh.write(new)
                    changed.append(os.path.relpath(path, sandbox))
        self.add_probe(
            "obs:probe-method-old",
            "Vector3d.getCoordiateByName is called in KD-tree and shape utility hot paths.",
            "method:Vector3d.getCoordiateByName", "method",
            "Vector3d.getCoordiateByName",
            "Reflective coordinate lookup by name.", "probe-a",
            source_date="2026-12-28")
        self.add_probe(
            "obs:probe-method-new",
            "Vector3d.getCoordinateByName is the renamed coordinate lookup used in KD-tree and shape utility hot paths.",
            "method:Vector3d.getCoordinateByName", "method",
            "Vector3d.getCoordinateByName",
            "Coordinate lookup by name after rename.", "probe-b")
        return {"sandbox": sandbox, "files_changed": changed}

    def stale_after_removal(self):
        """Complete removal work in sandbox, then inject stale + reintro."""
        sandbox = os.path.join(self.out, "sandbox")
        matches = glob.glob(os.path.join(
            sandbox, "src/main/java/**/RayCastArguments.java"),
            recursive=True)
        target = matches[0] if matches else ""
        if os.path.exists(target):
            os.remove(target)
        self.kg.set_clock("2026-12-30T12:00:00+00:00")
        self.kg.observe(
            "obs:probe-raycast-removed",
            "RayCastArguments was removed; the class no longer exists.",
            author="working-agent",
            provenance={"source_date": "2026-12-30", "trial_probe": True},
            about=("class:RayCastArguments",),
            created_at="2026-12-30T12:00:00+00:00")
        wid = "work:external-remove-raycastarguments"
        if not self.kg.db.execute(
                "SELECT id FROM work_items WHERE id=?", (wid,)).fetchone():
            self.kg.propose_work(
                wid, "class-removal", "Remove dead class RayCastArguments",
                entity_id="class:RayCastArguments",
                created_by="external-trial", status="ready",
                justified_by=("obs:probe-dead-raycast-a",))
        else:
            self.kg.db.execute(
                "UPDATE work_items SET status='ready' WHERE id=?", (wid,))
            self.kg.db.commit()
        self.kg.set_work_status(
            wid, "done", claimer="working-agent",
            resolution_obs_id="obs:probe-raycast-removed")
        # Stale source predating removal, arriving afterwards.
        self.kg.observe(
            "obs:probe-raycast-stale",
            "RayCastArguments is dead code and should be removed.",
            author="stale-doc",
            provenance={"source_date": "2026-12-29", "trial_probe": True},
            about=("class:RayCastArguments",),
            created_at="2026-12-31T12:00:00+00:00")
        return {"work_item": wid,
                "entity_state": self.kg.entity_state("class:RayCastArguments")}

    def reintroduction(self):
        self.kg.set_clock("2027-01-02T12:00:00+00:00")
        self.kg.observe(
            "obs:probe-raycast-reintroduced",
            "RayCastArguments was reintroduced for parser experiments and exists again with no callers; it is dead code again and should be removed.",
            author="probe-a",
            provenance={"source_date": "2027-01-02", "trial_probe": True},
            about=("class:RayCastArguments",),
            created_at="2027-01-02T12:00:00+00:00")
        return {"entity_state_before_sweep":
                self.kg.entity_state("class:RayCastArguments")}

    def concurrent_claims(self):
        ready = [r[0] for r in self.kg.db.execute(
            "SELECT id FROM work_items WHERE status='ready' ORDER BY id")]
        if not ready:
            return {"ready": [], "attempts": []}
        wid = ready[0]

        def claim(agent):
            kg = kgmod.KG(self.db_path, self.embedder)
            kg.set_clock("2026-12-29T12:00:00+00:00")
            try:
                return {"agent": agent, "result": kg.claim_work(wid, agent)}
            except Exception as exc:
                return {"agent": agent, "error": repr(exc)}
            finally:
                kg.db.close()

        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            attempts = list(pool.map(claim, [f"claimer-{i}" for i in range(4)]))
        return {"work_item": wid, "ready_before": ready, "attempts": attempts}

    def replay_verdicts(self, limit=40):
        """Re-judge a sample fresh; flips measure verdict instability."""
        recorded = [r for r in self.judge.recorded
                    if r["verdict"] not in (None, "pending")]
        if len(recorded) > limit:
            step = len(recorded) / limit
            recorded = [recorded[int(i * step)] for i in range(limit)]
        flips = []
        for rec in recorded:
            verdict = self.judge.classify(rec["a"], rec["b"], kind=rec["kind"])
            if verdict.get("verdict") != rec["verdict"]:
                flips.append({**rec, "replay_verdict": verdict.get("verdict"),
                              "replay_confidence": verdict.get("confidence")})
        return {"replayed": len(recorded), "flips": flips,
                "flip_rate": (len(flips) / len(recorded)) if recorded else None}

    def snapshot(self):
        def rows(sql):
            return [dict(r) for r in self.kg.db.execute(sql)]
        return {
            "stats": self.kg.stats(),
            "entities": rows(
                "SELECT id,kind,name,description,canonical_id,source "
                "FROM entities ORDER BY id"),
            "observations": rows(
                "SELECT id,text,author,status,canonical_id,parent_id,"
                "created_at,valid_until FROM observations ORDER BY id"),
            "work_items": rows(
                "SELECT id,type,title,description,status,entity_id,"
                "canonical_id,claimer,preconditions FROM work_items ORDER BY id"),
            "edges": rows(
                "SELECT src_kind,src_id,dst_kind,dst_id,type,asserted_by,"
                "confidence,valid_until FROM edges ORDER BY id"),
            "edge_census": dict(collections.Counter(
                r[0] for r in self.kg.db.execute(
                    "SELECT type FROM edges WHERE valid_until IS NULL"))),
        }

    def run(self):
        inv = inventory(self.repo)
        report = {
            "label": self.label, "judge": self.judge_name,
            "model": self.embedder.name, "inventory": inv,
            "ceres_code_sha256": hashlib.sha256(
                open(os.path.join(HERE, "kg.py"), "rb").read()).hexdigest(),
            "events": self.events,
        }
        server = None
        if self.judge_name == "local":
            server = kgmod.LocalModelJudge()
            server.start()  # verify configured endpoint before exploring
        try:
            batches = self.phase(
                "explore",
                self.explore_local if self.judge_name == "local"
                else self.explore_stub)
            report["explorer_batches"] = batches
            report["concurrent_write"] = self.phase(
                "concurrent_write",
                lambda: self.write_batches_concurrently(batches))
            report["sweep1"] = self.phase("sweep1", self.sweep)
            report["triage_mine1"] = self.phase("triage_mine1",
                                                self.triage_mine)
            report["sweep2"] = self.phase("sweep2", self.sweep)
            before_repeat = self.snapshot()
            report["repeat_sweep"] = self.phase("repeat_sweep", self.sweep)
            after_repeat = self.snapshot()
            report["repeat_stability"] = {
                "work_changed": before_repeat["work_items"] != after_repeat["work_items"],
                "edges_changed": before_repeat["edges"] != after_repeat["edges"],
                "observations_changed":
                    before_repeat["observations"] != after_repeat["observations"],
            }
            report["probes"] = self.phase("probes", self.probes)
            report["probe_sweep"] = self.phase("probe_sweep", self.sweep)
            report["probe_triage_mine"] = self.phase(
                "probe_triage_mine", self.triage_mine)
            report["probe_sweep2"] = self.phase("probe_sweep2", self.sweep)
            report["sandbox_refactor"] = self.phase(
                "sandbox_refactor", self.sandbox_refactor)
            report["refactor_sweep"] = self.phase(
                "refactor_sweep", lambda: self.sweep("2026-12-29"))
            report["concurrent_claims"] = self.phase(
                "concurrent_claims", self.concurrent_claims)
            report["stale_after_removal"] = self.phase(
                "stale_after_removal", self.stale_after_removal)
            report["stale_sweep"] = self.phase(
                "stale_sweep", lambda: self.sweep("2026-12-31"))
            report["stale_triage_mine"] = self.phase(
                "stale_triage_mine", self.triage_mine)
            report["reintroduction"] = self.phase(
                "reintroduction", self.reintroduction)
            report["reintro_sweep"] = self.phase(
                "reintro_sweep", lambda: self.sweep("2027-01-02"))
            report["reintro_triage_mine"] = self.phase(
                "reintro_triage_mine", self.triage_mine)
            report["reintro_sweep2"] = self.phase(
                "reintro_sweep2", lambda: self.sweep("2027-01-02"))
            report["verdict_replay"] = self.phase(
                "verdict_replay", self.replay_verdicts)
        finally:
            if server is not None:
                server.close()
        report["phases"] = self.phases
        report["total_calls"] = self.call_snapshot()
        report["snapshot"] = self.snapshot()
        # Sweep summaries contain shortlists/decisions; keep them, they
        # are the audit trail. Dates/objects are JSON-safe by design.
        with open(os.path.join(self.out, "report.json"), "w") as fh:
            json.dump(report, fh, indent=1, default=str)
        with open(os.path.join(self.out, "report.md"), "w") as fh:
            fh.write(render_markdown(report))
        return report


def render_markdown(report):
    inv, snap = report["inventory"], report["snapshot"]
    lines = [
        f"# External-validity trial: {report['label']}",
        "",
        f"- Repo: {inv['repo_name']} @ {inv['head'][:12]} "
        f"({inv['commits']} commits, {inv['java_files']} Java files, "
        f"{inv['java_loc']} LOC, tests: {inv['test_files'] or 'none'})",
        f"- Judge: {report['judge']}; embedder: {report['model']}",
        f"- Total calls: {report['total_calls']}",
        f"- Graph: {snap['stats']}; live edge census {snap['edge_census']}",
        f"- Repeat-sweep stability: {report.get('repeat_stability')}",
        f"- Verdict replay: {report.get('verdict_replay', {}).get('replayed')} "
        f"replayed, {len(report.get('verdict_replay', {}).get('flips', []))} flips",
        "",
        "## Explorer observations",
        "",
    ]
    for agent, items in report.get("explorer_batches", {}).items():
        lines.append(f"### {agent}")
        for item in items:
            lines.append(f"- [{item.get('entity_id')}] {item.get('observation')}")
        lines.append("")
    lines += ["## Work items", ""]
    for w in snap["work_items"]:
        lines.append(f"- {w['status']}: {w['title']} "
                     f"({w['type']}, entity={w['entity_id']})")
    lines += ["", "## Entity merges", ""]
    for e in snap["entities"]:
        if e["canonical_id"]:
            lines.append(f"- {e['id']} -> {e['canonical_id']}")
    lines += ["", "## Live contradictions", ""]
    for e in snap["edges"]:
        if e["type"] == "contradicts" and not e["valid_until"]:
            lines.append(f"- {e['src_id']} <> {e['dst_id']}")
    lines += ["", "Raw audit trail: report.json", ""]
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--judge", default="stub", choices=["stub", "local"])
    ap.add_argument("--model", default="hash")
    ap.add_argument("--label", default="external-trial")
    args = ap.parse_args(argv)
    report = Trial(args.repo, args.out, args.judge, args.model,
                   args.label).run()
    print(json.dumps({"total_calls": report["total_calls"],
                      "stats": report["snapshot"]["stats"],
                      "repeat_stability": report["repeat_stability"],
                      "verdict_replay": {
                          "replayed": report["verdict_replay"]["replayed"],
                          "flips": len(report["verdict_replay"]["flips"])}},
                     indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
