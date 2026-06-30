# 07 — Behavioral (STAR) & AI-Agent Working Style (Q&A)

Use STAR (Situation–Task–Action–Result). For the AI-Agent questions, tie answers to how you actually work — including building this very prep repo with an agent. Keep S/T short, spend time on Action (your judgment), quantify Result.

---

## Q1. Tell me about a hard storage bug you root-caused with logs + metrics + trace.

**Model answer (STAR template — adapt your real story).**
- **S.** A distributed object store showed intermittent P99 write spikes (10× normal) in production every few hours, no errors.
- **T.** I owned finding root cause and a regression test so it couldn't recur.
- **A.** I started from metrics (Prometheus) to pin *when* spikes occurred and correlated with a periodic background task; distributed traces localized the slow span to the metadata/index write path; logs at those timestamps showed RocksDB write stalls (L0 backup) coinciding with compaction. I confirmed with `iostat` (device saturation) and RocksDB stall counters. I reproduced in the lab with a write-heavy replayer + compaction trigger, then verified the fix (compaction tuning + rate limiting) removed the stall.
- **R.** P99 write dropped from ~200ms spikes to stable <20ms; I added a soak test with a P99-stability gate so any regression is caught pre-release.

**Key points to hit**
- Metric (when) → trace (where) → log (why) → system counter (confirm) flow.
- Reproduce in lab, verify fix, add a regression gate.
- Quantified before/after; closed the loop with dev.

---

## Q2. Describe a cross-team conflict and how you resolved it.

**Model answer.**
- **S.** Dev believed a customer-impacting consistency issue was a test-harness artifact; release was at risk.
- **T.** Get to truth fast without escalating into blame.
- **A.** Instead of arguing, I made the bug undeniable: a minimal deterministic reproducer with a linearizability checker showing a real violation under partition, plus the trace/log evidence chain. I framed it as "here's the invariant that broke and the exact history," focused on the shared goal (ship a correct product), and proposed a joint debugging session rather than throwing it over the wall.
- **R.** Dev accepted the bug within a day, fixed it before release; the reproducer became a permanent regression test. The relationship improved because I led with evidence, not opinion.

**Key points to hit**
- Resolve with reproducible evidence, not opinion; shared goal framing.
- Minimal reproducer + invariant + evidence chain.
- Outcome quantified; relationship preserved + permanent test added.

---

## Q3. Tell me about a time you had to prioritize under pressure / limited time.

**Model answer.**
- **S.** A release deadline with only days and a large untested surface after a storage-engine change.
- **T.** Maximize risk coverage in the time available.
- **A.** I prioritized by risk = impact × likelihood × detectability: data-integrity and consistency tests first (highest impact, can't ship a corruption bug), then the SLO-critical paths and the code that actually changed (regression risk concentrates there), deprioritizing rare cascading faults with explicit rationale. I parallelized by delegating boilerplate test generation to an AI agent so I could focus the human hours on the integrity oracle and the risky changed paths.
- **R.** Found two release-blocking integrity bugs in the changed path; shipped on time with a documented, deliberate risk decision rather than a blind gamble.

**Key points to hit**
- Risk-based prioritization (impact × likelihood × detectability); protect integrity first.
- Concentrate on changed code; explicit, documented trade-offs.
- Used AI agents to free human hours for high-judgment work.

---

## Q4. Tell me about a test platform/framework you built.

**Model answer.**
- **S.** Manual, inconsistent perf/reliability testing meant regressions slipped through and results weren't reproducible.
- **T.** Build an automated platform for regression + stress + chaos with trustworthy results.
- **A.** I designed a data-driven harness: declarative test matrices, pinned reproducible environments, full observability (Prometheus/Grafana/trace/logs) captured per run and joined by trace IDs, automatic baseline comparison with statistical tolerance, and a CI release gate. I integrated fault injection (Chaos Mesh/tc/dmsetup) and an integrity/linearizability oracle. I drove flake rate down because an untrustworthy gate is worse than none.
- **R.** Cut time-to-result per release from days to hours, caught N regressions before customers, and gave the team a shared source of truth. (Quantify with your real numbers.)

**Key points to hit**
- Data-driven + reproducible + full observability + auto baseline diff + gate.
- Integrated chaos + integrity oracle; drove down flake rate.
- Quantified efficiency + regressions caught.

---

## Q5. Tell me about mentoring or raising the team's testing bar.

**Model answer.**
- **S.** Junior engineers wrote tests that asserted "no crash" but missed silent correctness/SLO issues.
- **T.** Level up the team's testing rigor.
- **A.** I introduced the principle that every test needs a real oracle (SLO + integrity/linearizability), ran reviews focused on "what invariant does this prove and how could it silently pass while broken," paired on building correctness oracles, and created reusable templates/frameworks so good patterns were the path of least resistance. I also taught the metric→trace→log localization flow with real incidents.
- **R.** Test escapes dropped, juniors started catching subtle consistency bugs, and the oracle-first mindset became the team norm.

**Key points to hit**
- Teach oracle-first (SLO + integrity), not "no crash".
- Reviews + pairing + reusable templates make good patterns easy.
- Quantified: fewer escapes, raised team capability.

---

## Q6. A test you wrote gave a false pass and a bug shipped. What happened?

**Model answer.**
- **S.** A reliability test "passed" but a failover bug reached a customer.
- **T.** Own it, fix it, prevent the class of error.
- **A.** Root cause: the test verified the service came back up but had no RPO oracle, so it missed a few lost writes (coordinated-omission-style blind spot at the correctness layer). I owned it transparently, added a sequenced write-verify RPO oracle, and audited the whole suite for other "no-real-oracle" tests, fixing several. I treated it as a process gap, not just one bug.
- **R.** The failover bug class is now caught automatically; the audit found and hardened several weak tests. I'm candid that the lesson — every test needs a falsifiable oracle — now shapes how I review all tests.

**Key points to hit**
- Own it transparently; root-cause the missing oracle, not just the symptom.
- Fix the class (audit suite), not the instance.
- Lesson: falsifiable oracle for every test.

---

## Q7. How do you use AI Agents in your testing workflow?

**Model answer.** I treat AI agents as virtual collaborators for the high-volume, low-judgment work so I can focus on architecture and decisions — exactly the AI-Native model this team is building. Concretely: agents generate test-harness boilerplate, parameterized test-matrix code, CRUD/setup/teardown, mock data, documentation, and first-draft reports from a spec I write; they help triage logs and draft root-cause hypotheses; they scaffold new fault-injection definitions. I keep human ownership of the things that need judgment: the workload/access/pressure model, the correctness oracle, the fault matrix, the SLO thresholds, and the interpretation of results. The division is "agent does the typing, I own the thinking and the verification." Tooling-wise I drive them via natural-language specs against an AI-First CI/CD, and I always review generated code against the test's intent.

**Key points to hit**
- Agents = virtual collaborators for boilerplate/CRUD/tests/docs/triage drafts.
- Human owns model, oracle, fault matrix, thresholds, interpretation.
- "Agent types, I think and verify"; natural-language specs + AI-First CI/CD.

---

## Q8. How do you decompose a complex test task and delegate it to an agent?

**Model answer.** I decompose top-down into a spec the agent can execute and I can verify. For "test the KVCache store" I first do the human-judgment layer myself: define the access/pressure model, the SLOs, the oracle, and the fault matrix. Then I break the work into well-scoped, independently-verifiable units — e.g., "generate a parameterized fio/replayer job for scenario X with these parameters," "generate the Prometheus queries and a Grafana panel for these metrics," "scaffold a Chaos Mesh NetworkChaos experiment for this partition," "write the report template" — each with a clear interface, inputs/outputs, and an acceptance check. I give the agent context (the model + examples + constraints), let it produce, then verify against the acceptance check and integrate. Small, verifiable, well-specified units with clear success criteria is the key — vague mega-prompts produce unverifiable output.

**Key points to hit**
- Human does judgment layer first (model/SLO/oracle/fault matrix).
- Decompose into small, independently-verifiable units with clear interfaces + acceptance checks.
- Provide context/examples/constraints; verify against acceptance criteria; integrate.
- Avoid vague mega-prompts.

---

## Q9. How do you become a "10x / 超级个体" engineer with AI?

**Model answer.** The leverage isn't typing faster — it's moving up the value stack. AI handles the repetitive 80% (boilerplate, CRUD, first-draft tests/docs, triage), which frees me to spend my time on the 20% that compounds: system architecture, decomposing ambiguous requirements into testable models, technical decisions, and finding the bugs/risks that matter. I become a force multiplier by encoding my expertise into reusable assets — workload models, oracles, agent prompts/specs, frameworks — so each problem solved makes the next one cheaper, and by parallelizing: orchestrating several agent-driven workstreams while I review and steer. The multiplier comes from judgment + leverage + reuse, with verification as the non-negotiable backstop so speed never costs correctness.

**Key points to hit**
- Move up the value stack: architecture/decomposition/decisions, not typing.
- Encode expertise into reusable assets (models, oracles, specs, frameworks).
- Parallelize agent workstreams + steer; verification is the backstop.
- Multiplier = judgment × leverage × reuse.

---

## Q10. How do you ensure the quality of AI-generated test code?

**Model answer.** AI-generated test code is guilty until verified — a wrong test is worse than no test because it gives false confidence. My controls: (1) I write a precise spec with the intent and acceptance criteria up front so there's something to verify against. (2) I review every generated test for what invariant it actually proves and how it could silently pass while broken (the false-pass risk). (3) I validate the test itself — mutation-style: does it actually fail when I inject the bug it's supposed to catch? A test that can't fail is worthless. (4) I keep the oracle human-owned, since that's where correctness lives. (5) Standard hygiene: code review, lint, run in CI, check for flakiness. The principle: agents accelerate generation, humans guarantee that the test is falsifiable and actually catches the failure it targets.

**Key points to hit**
- A wrong test is worse than none (false confidence).
- Spec + acceptance criteria; review for the invariant + false-pass risk.
- Validate the test by injecting the bug (does it fail when it should?).
- Human-owned oracle; CI/lint/flake hygiene.

---

## Q11. Tell me about a time you pushed back on shipping / made a quality call.

**Model answer.**
- **S.** Pressure to ship despite an intermittent data-integrity signal some thought was noise.
- **T.** Make the right call on a corruption-class risk.
- **A.** I held the line on the principle that we never ship a potential silent-corruption bug, but I didn't just say "no" — I time-boxed an investigation, built a deterministic reproducer proving it was real (not noise), quantified the customer impact, and presented the risk/decision to stakeholders with evidence so it was an informed business decision, not a veto.
- **R.** Leadership agreed to a short slip; we shipped without the corruption bug. Holding the line with evidence (not just authority) built trust for future calls.

**Key points to hit**
- Hold the line on corruption/data-loss class risks.
- Don't just veto — investigate, reproduce, quantify, present the decision.
- Evidence-based influence builds long-term trust.

---

## Q12. How do you handle a flaky test in your automated platform?

**Model answer.** Flaky tests erode trust in the whole gate, so I treat flakiness as a real bug, not noise to retry away. First I quarantine it (so it doesn't block the pipeline) but never just delete or blindly retry — auto-retry hides real intermittent product bugs (a real race or a real tail-latency spike often looks "flaky"). I root-cause: is it the test (timing assumptions, unpinned environment, shared state) or the product (a genuine race/tail issue the test correctly caught)? I fix test-side flakiness (proper waits/oracles, isolation, pinned env) and escalate product-side intermittency as a real defect. I track flake rate as a platform health metric because a noisy gate gets ignored.

**Key points to hit**
- Flaky = a bug; never blind-retry (it hides real intermittent product bugs).
- Quarantine, then root-cause test-side vs product-side.
- Fix test hygiene; escalate real product intermittency; track flake rate.

---

## Q13. How did you build this interview-prep repo, and what does it show about your working style?

**Model answer.** I built it the AI-Native way this team values. I owned the high-judgment layer: defining the structure, the grounding facts (XSKY products, KVCache access/pressure model, the test-design framework), and the standard that every technical answer must end in "how I'd test it." Then I decomposed it into well-scoped units — one file per topic with a clear spec (count, depth, required subtopics) — and delegated the drafting/boilerplate to an AI agent, while I owned accuracy, senior depth, and the testing orientation as the verification layer. It mirrors exactly how I'd run a test platform: human owns model/oracle/decomposition, agent does volume, human verifies. The repo is itself evidence of decompose-delegate-verify at work.

**Key points to hit**
- Human owns structure/facts/standards; agent drafts; human verifies accuracy + depth.
- Decompose into scoped units with clear specs (mirror of test-platform workflow).
- The repo itself demonstrates decompose → delegate → verify.

---

## Q14. Where do you want to grow, and why this role at XSKY?

**Model answer.** I want to be a senior test architect at the frontier where storage meets AI infrastructure — and KVCache acceleration is exactly that frontier: it turns LLM serving economics into a storage tail-latency and hit-ratio problem, which is a genuinely new and high-leverage testing domain. XSKY's MeshFusion is a real product making strong claims (40GB/s, stable P99, 2–5× QPS) that need rigorous, senior validation, and the AI-Native working model matches how I already work — using agents for leverage while I focus on architecture and judgment. I bring deep distributed-storage testing and want to grow into defining how this emerging class of AI-storage systems gets validated. It's the rare role where my existing depth and where I want to go line up exactly.

**Key points to hit**
- Genuine motivation: storage × AI-infra frontier; KVCache = storage tail/hit-ratio problem.
- Product-specific: validate MeshFusion's strong claims rigorously.
- AI-Native model fits how you work; growth into AI-storage test architecture.
- Alignment of existing depth and future direction.
