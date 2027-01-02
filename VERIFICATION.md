# Checking AxiomForge X

The [baseline import](https://github.com/shivam1-dotcom/google-harnessing-kaggle-/commit/e73e7fef6dab52a33c885cf18d447cd17426fc74) has the same source tree as [the offline baseline](https://github.com/shivam1-dotcom/google-harnessing-kaggle-/commit/b08d9d11063a93e47fbe6e11dc73e8c823fa8ec2). The matched baseline table describes that tree. Each subsequent check identifies its own revision. The examples use invented inputs. No official task, grader, development export, sponsored inference or submission is represented here.

## Integrated worker

Start with [the combined example](tests/test_integrated_delivery.py). The measurement changes from 4 to 5 m while the width stays at 2 m. This takes the area from 8 to 10 m². Adding 12.5% raises the corrected requirement to 11.25 m².

```sh
python -m pytest -q tests/test_integrated_delivery.py
python -m pytest -q tests/test_dc_limit.py tests/test_linked_action.py
```

- **Evidence.** The [project reader](axiom/project.py) tracks two issues and relates a proposed application edit to its saved [measurement](axiom/action_basis.py). A conflicting approval prevents the worker from choosing a length.
- **Verification.** The worker checks the formula cells and preserved layout in the [workbook](axiom/checks/template.py), the [printed totals and bars](axiom/checks/report.py) and the [geometry](axiom/checks/envelope_geometry.py). It checks both the computed and the reported voltage drop against a hard project limit.
- **Repair.** In the packaged exercise the worker regenerated six files and retained two unaffected outputs. It issued a single 5,000 mm edit to the simulated record. A lost reply calls for a fresh observation. A later source change can leave the result unresolved because application state and files cannot be committed atomically.

The example uses scripted proposals and temporary storage. The original run and a repeat from the reconstructed source ZIP gave the same measurements. The blank PDF page and character advances in `axiom/report-paper.pdf` and `axiom/report-fonts.json` were generated locally with ReportLab 4.4.10. The page uses standard PDF font names and contains no embedded font program. A local Poppler installation warned about its missing Symbol display font. The measured labels and bars remained visible on both inspected pages.

## Reproduce the 12,000-test run

The [frozen worker](https://github.com/shivam1-dotcom/google-harnessing-kaggle-/commit/5620bac1f4bb98cdf7339d5c4ac2b9a1a17d16db) passed all 12,000 cases on Windows and the same 12,000 on Linux. Both runs used CPython 3.12. The Linux guest had no external network, ran under UID 1000 and took 2,004.625 seconds including setup. Two deliberately disconnected controls failed for the expected reason on each platform. These controls run separately from the passing suite.

Start on the current integrated-review branch in a fresh clone with the [development dependencies](README.md#start-offline). Run from the repository root. Keep a copy of the [report verifier](tools/suite_identity.py) outside the checkout so it remains available on the earlier commit. Its pytest hook gives workbook bytes unambiguous names, including the distinction between a newline and a literal backslash followed by `n`. Use a fresh directory for the outputs.

```sh
set -eu
mkdir ../axiom-test-helper
git show HEAD:tools/suite_identity.py > ../axiom-test-helper/axiom_suite.py
git switch --detach 5620bac1f4bb98cdf7339d5c4ac2b9a1a17d16db
test "$(git rev-parse 'HEAD^{tree}')" = 45eac5b8895f4ccf8c03e1b44277b78aced4cfae
PYTHONPATH="$(cd ../axiom-test-helper && pwd)" PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTEST_PLUGINS=pytest_asyncio.plugin,axiom_suite python -m pytest -q --tb=short --junitxml ../axiom-tests.xml tests
python -I -B ../axiom-test-helper/axiom_suite.py ../axiom-tests.xml --expect 823a16383a9ae1e641889dbdd2d8c2aa2de6e1fe667691609eb58b4c5eb1d227
python -m tools release-check --source-only
```

Expect Git tree `45eac5b8895f4ccf8c03e1b44277b78aced4cfae`. The check compared individual test identities. For two parametrized workbook fixtures, generated timestamps vary. The comparison retained member order, names and content while excluding ZIP and Office creation or modification times. To check that a new run retains every earlier test, use the verifier with the new XML as its first argument and `--contains ../axiom-tests.xml`. Matching test names check coverage. The source commit and a clean checkout establish which code was run. The newer work on disputed issues and hidden formula inputs has separate targeted tests.

### Two local model checks

Each model used a separate local configuration with a preloaded Linux builder. Both passed the file, model, listener, smoke and MCP checks from the [pinned public kit](https://github.com/google-research/ple/tree/40357c967e22240509792623c54ffd4a61e044d3). The service column covers those stages and the cancellation attempt. Each timing is one observation.

| Local model | Passed stages | Cancellation | Build seconds | Service seconds |
|---|---:|---|---:|---:|
| Qwen3 1.7B Q8 | 5 | Skipped after early completion | 159.14 | 52.15 |
| Qwen3 0.6B Q8 | 6 | Passed | 147.33 | 108.22 |

A cancellation attempt that ends before the kit sends the request gives no evidence about live interruption. A separate scripted test exercised cancellation. Both local checks warned about missing task exports. The standard full kit command, sponsored deployment and official grader remain untested. Do not use these software tests to estimate a benchmark score.

## Check the merged worker

The [tested source](https://github.com/shivam1-dotcom/google-harnessing-kaggle-/commit/981f8d3c5d5c473a91ac36e2f2e24f6eea060ad9) joins the [register and repair changes](https://github.com/shivam1-dotcom/google-harnessing-kaggle-/commit/96e29b0bff616da4a85c6446a5379d7bd2f8557c), the [operator changes](https://github.com/shivam1-dotcom/google-harnessing-kaggle-/commit/b5803a2aceef2987c8e2b1a438eb1dee0808102b) and the permission fix below. Its clean Windows run passed all 24 stages. The Windows suite and the unprivileged Linux guest each passed the same 6,729 tests. Two intentionally broken controls failed as expected on both systems. The Linux run took 1,392.235 seconds including setup, with the guest network disabled. The two suite totals cover the same test identities.

For the most relevant regression checks, use the [locked environment](README.md#start-offline) and run these commands from the entry root.

```bash
python -m pytest -q tests/test_repair_transfer.py tests/test_repair_transfer_gaps.py tests/test_repair_transfer_registers.py tests/test_repair_transfer_selective.py
python -m pytest -q tests/test_dispatch_permission.py tests/test_permission_context.py
python -m pytest -q tests/test_operator_exports.py tests/test_operator_outcomes.py
```

### When a later reading should change a file

A new setting-out survey can move two stations by the same amount. The coordinate table must change. The length between stations and the area computed from it should stay the same. An old record still present at an explicitly cited JSON index is a poor reason to undo a correct calculation. An approved successor needs a matching station and a printed revision link. An unresolved station blocks a coupled change while an unrelated reserve quantity can still be fixed.

A separate comparison used 12 invented surveys with eight variations each. The observer computed integer reference values, checked the original and saved files through the in-memory bridge and counted unsupported replacements. Each policy saw the same inputs on the [earlier delivery](https://github.com/shivam1-dotcom/google-harnessing-kaggle-/commit/116d13273d96bb38329ebabcaa8837768e51d1a6) and the integrated worker. The 36 deliberately unresolved cases required deferral of the coupled change and a successful independent repair.

| Synthetic survey check, per policy | Earlier | Integrated |
|---|---:|---:|
| Projects meeting all conditions | 12/96 | 96/96 |
| Files correctly kept byte-for-byte | 204/228 | 228/228 |
| Previously correct files damaged | 24 | 0 |

Policies C and E each gained 84 cases and lost none. Across the 96 correct pairs on the integrated worker, C regenerated 384 files and recomputed 192 expressions. E regenerated 156 files and recomputed 60 expressions. Both promoted 156 changed files and made 3,516 file requests. The 59.4% reduction in regeneration establishes no savings in model calls, time or fees. The public tests above illustrate these mechanisms. The additional 96-case comparison is separate from the test suite.

### Recheck permission at the moment of application

A separate scripted check sent 12 jobs through the full worker and reopened the results on local storage. The earlier worker completed 9 correctly and attempted three unauthorized edits after a permission changed. The integrated worker passed all 12, with no unauthorized edit, missed authorized edit, duplicate or incorrect confirmation. In every job six related files changed and two remained untouched. The model and application were simulated. This exercise included a lost reply and changes to source and record contents after preview.

### Review a completed evaluation

Follow [the operator guide](OPERATOR.md) for the kit commands and version assumptions. The importer checks the attempt count, selected result rows, dataset revision, run manifest and export hashes. A missing result stays unmeasured. Re-import verified entries that lack file digests from the trusted original run into a fresh private ledger. Recording an attempt and obtaining a usable export are separate requirements.

## Check history

### Correction approval and branch checks

A change to the bytes between rows requires a single clear grant in the task instructions. The [reviewed guard](https://github.com/shivam1-dotcom/google-harnessing-kaggle-/commit/7cfa73570a01d60bdf58659880f34bdb65c4b92d) falls back to the original digest when the permission is contested. A correct table with that original digest can still be used. A separate instruction to replace a superseded drawing does not revoke the grant.

The 12 explicit and withdrawn permission controls went from 2 to 12 passing on the first local revision. Follow-up wording checks found 16 incorrect permissions among 30 probes. After adding the context checks, all 30 matched their expected decisions. All 68 focused tests then passed, including the original 12. These development examples guided the change and do not establish general language understanding. A conservative refusal can require an exact-byte copy.

To repeat the focused checks on the reviewed revision, run this in its clean checkout with the locked development dependencies.

```bash
python -m pytest -q tests/test_dispatch_permission.py tests/test_permission_context.py
```

### Earlier paired delivery

The [Windows and Linux build](https://github.com/shivam1-dotcom/google-harnessing-kaggle-/commit/9d805671f456b790fac121b26a9b77b0827f202b) has the same files as [the end of the five-commit series](https://github.com/shivam1-dotcom/google-harnessing-kaggle-/commit/116d13273d96bb38329ebabcaa8837768e51d1a6). The two histories support different installation paths. They describe the same test population. Its clean Windows checkout completed 24 acceptance steps. An unprivileged Linux guest with no network interface ran the same 6,504 tests, including all 5,694 earlier test identities. The two negative controls failed on their expected assertions on both platforms. The Linux job took 1,420.297 seconds including setup. The later approval correction above has separate evidence.

The earlier and revised workers saw identical additional tests. Operator changes were held constant. All four runtime changes were evaluated together, so this comparison cannot isolate the effect of one change.

| Synthetic checks | Before | After | Newly passing | Regressions |
|---|---:|---:|---:|---:|
| Coordinate references | 60/128 | 128/128 | 68 | 0 |
| Balance at loaded stations | 56/108 | 108/108 | 52 | 0 |
| Output destinations | 34/257 | 257/257 | 223 | 0 |
| Table record separators | 121/231 | 231/231 | 110 | 0 |
| Total | 271/724 | 724/724 | 453 | 0 |

The 60 scripted cases through the serving interface improved from 28 to 60 passes and are included in the table. These tests cover both valid changes and refusals. They do not estimate model accuracy. The separate permission issue below shows a failure outside the original comparison.

At 52 kN, a displacement of 1 mm leaves a 52 N·m moment. A distant unloaded station inflated the previous tolerance. The delivery checks loaded positions and requires a confirmed common coordinate reference. It cannot prove that two identical grid labels denote the same physical datum or account for unmodelled couples.

### Portable example and local models

The same installer restored the 273-file build at [9d80567](https://github.com/shivam1-dotcom/google-harnessing-kaggle-/commit/9d805671f456b790fac121b26a9b77b0827f202b) on Windows and Linux. Each run checked the reopened drawings, workbook, report, schedule, memo and simulated edit. Both refused to replace an existing installation. The first Windows attempt stopped when the drawing library could not find a home directory. Giving the isolated example its own temporary profile fixed that problem without changing the worker.

The Qwen3 1.7B and 0.6B profiles each passed the six local checks for files, model access, startup, smoke, MCP and cancellation. Neither skipped a check. The builder took 190.29 seconds for 1.7B and 160.05 seconds for 0.6B. These timings cover one build per profile and cannot establish a model speed difference.

Each profile changed only the development configuration. Both used the proposed install and serve commands, a preloaded offline builder, the ordinary serving base and the pinned kit’s Python checks. Both warned that official exports were absent. These tests exercised the two local Q8_0 models from one family. For this revision the stock CLI release path, proposed sponsored model and real PLE exports remain unverified.

### When format approval changes

A later instruction can withdraw an earlier permission. At [116d132](https://github.com/shivam1-dotcom/google-harnessing-kaggle-/commit/116d13273d96bb38329ebabcaa8837768e51d1a6) the application preview can accept a change between LF and CRLF in a newly generated table if it recognizes permission in the task. An independent follow-up tested 15 wordings on each of CSV and TSV. The permission check gave 20 incorrect approvals and no incorrect refusals in those 30 targeted probes. These observations cover the decision function only. They do not show that an external application was changed.

For example, the first sentence below permits both forms. The second cancels that permission.

> CSV outputs may use LF or CRLF line endings. This permission is withdrawn.

Keep the original file digest binding when approval is uncertain. Treat a change to a quoted field, record content or a previously bound version as a separate conflict. A superseded **drawing** alone says nothing about record separators. Keep both withdrawals and unrelated drawing revisions in the regression tests. When a write response is lost, observe the saved application state before considering a new edit.

### Mixed engineering files and application edits

[690c5f8](https://github.com/shivam1-dotcom/google-harnessing-kaggle-/commit/690c5f80438a6da2cdd71236fac4b40a513cd7fa) passed 5,694 tests on a fresh Windows checkout. This includes all 4,343 baseline identities and 22 combined checks. Earlier checks recur in later suites. Do not add their totals. A disconnected verifier caused the two expected failures and absent exports blocked the release check.

The 270-file source archive from that commit also passed all 5,694 tests in an unprivileged x86-64 Linux guest with no network interface. A host-side reader checked the test identities against the Windows run. The guest ran the pinned kit validator and local scripted sessions for plain files, linked delivery, an application edit and cancellation. Both negative controls failed on the expected assertion when verification was disconnected. The entire guest job took 1,295.312 seconds, including setup. This timing covers the local checks only. No model ran in this guest.

The targeted electrical controls improved from 75/112 to 112/112 before integration. Some tests check error handling and explanations. The three served cases that passed before became nine out of nine. The separate application comparison prevented six incorrect edits, but it also withheld three valid edits when a spreadsheet changed record separators. The initial integrated version still requires exact bytes. Coordinate frames, moment balance and quoted directory headings have separate failure cases described below.

## Follow one correction

Suppose the first design uses a superseded span. Recalculating its formulas from that same span will reproduce the error. The test starts with an internally consistent delivery and checks whether the worker can recognize and correct that problem.

1. The [evidence graph](axiom/evidence.py) tracks the source of a value and which calculations depend on it.
2. The [source checks](axiom/checks/sources.py) evaluate the evidence independently. A conflict without a clear authority calls for an unresolved result.
3. The [controller](axiom/control.py) allocates the remaining budget. The [repair code](axiom/repair.py) can regenerate affected outputs and protect an earlier verified version.

The [experiment](tools/experiment.py) runs the actual worker over loopback with scripted model replies. It checks the saved data independently and compares the input and unrelated file bytes. Inspect [the input generator](tests/fixtures.py) and [the service fixtures](tests/simulator.py) to see which behavior comes from the test.

## Reproduce the baseline

Use the [offline setup](README.md#start-offline) with CPython 3.12 and the pinned development packages. Keep results outside the checkout. Use a new output path for each run.

```sh
git rev-parse HEAD
python -m tools experiment --arms B C D E --output ../work/matched-review-01
python -m tools test
```

Read `design.json` for the source and input identities and `summary.json` for the totals. The baseline case digest is `26a11e5c0499bfb555e59d5d4e07ae344c099728edf773f7f090e641f3f4f672`. Later code can change the outcomes even when the assignments are the same.

## Matched scripted results

Each arm used the same 16 projects on the fetched GitHub import. The scripted reviewer in B supplies no fresh evidence. This measures whether the worker can recover without a helpful second proposal. Six contained obsolete inputs, five were clean and five had insufficient authority. A correction counted only after read-back. The last two columns total all 16 projects per arm.

| Policy | Obsolete inputs corrected | False alarms | Explicit abstentions | Files regenerated | Scripted calls |
|---|---:|---:|---:|---:|---:|
| B · general review | 0/6 | 0/5 | 0/5 | 0 | 64 |
| C · check and regenerate broadly | 6/6 | 0/5 | 5/5 | 24 | 53 |
| D · prioritize risk and regenerate dependents | 6/6 | 0/5 | 5/5 | 18 | 53 |
| E · fixed order and regenerate dependents | 6/6 | 0/5 | 5/5 | 18 | 53 |

All 64 initial deliveries were internally consistent. All 64 retained the original inputs and unrelated file. E regenerated six fewer files than C, a 25% reduction in this small exercise. Neither arm lost a correction. D and E tied here, so these data cannot establish that ordering by risk helped. Scripted calls do not measure token use, elapsed-time savings or model accuracy.

The baseline software suite passed 4,343 tests on Windows and in an unprivileged Linux guest. Those tests include controlled faults and service fixtures. The model specified in [the proposed configuration](submission.yaml) remains untested on the sponsored route.

## Check the binary workbook fixtures

A Windows and Linux comparison can give different test names even on identical code. Two register tests put a generated workbook in a parameter. ZIP and Office creation timestamps change during collection. Also, the default pytest display can print a line feed and the two characters `\n` identically.

In the first portable Linux check the test process exited successfully but the identity reader could not decode one workbook. The transfer failed. The original label was unavailable, so the precise cause remains uncertain. After explicit escaping, an independent clean installation completed all 28 local stages. The 4,343 baseline test identities matched the Windows set. The comparison retained workbook member names, their order and their contents, allowing the creation and modification timestamps to vary. It continued to require the original identity digest.

To exercise the six register cases, save this example outside the checkout and run it with the development interpreter **from the repository root**. Use a fresh output directory. This hook changes how pytest displays binary parameters. Escaping every single byte can exceed the Windows environment variable limit. Keep ordinary printable ASCII and escape the backslash itself.

```python
from pathlib import Path
from types import ModuleType
from xml.etree import ElementTree
import pytest


def pytest_make_parametrize_id(config, val, argname):
    if argname == "raw" and isinstance(val, bytes) and val.startswith(b"PK\x03\x04"):
        return "".join(chr(b) if 32 <= b < 127 and b != 92 else f"\\x{b:02x}" for b in val)
    return None


out = Path("../work/register-check-01").resolve()
out.mkdir(parents=True, exist_ok=False)
xml = out / "results.xml"
selection = "tests/test_registers.py::test_invalid_or_oversized_register_cannot_clear"
plugin = ModuleType("worksheet_labels")
plugin.pytest_make_parametrize_id = pytest_make_parametrize_id
code = pytest.main(["-q", "--junitxml", str(xml), selection], plugins=[plugin])
if code:
    raise SystemExit(code)
cases = ElementTree.parse(xml).findall(".//testcase")
books = [c for c in cases if "extra.xlsx-" in c.get("name", "")]
if len(cases) != 6 or len(books) != 2 or any(len(c) for c in cases):
    raise SystemExit("Check the test population and XML")
print("Six passing checks, including two binary workbooks")
```

This short check reports its own six outcomes. It does not perform the full cross-platform comparison. Keep generated XML outside Git because the labels can include complete file contents.

## Which development set was evaluated?

No development task has been graded here. A loader returning a table would still leave the evaluation and artifact export to the [competition kit](https://github.com/google-research/ple/tree/40357c967e22240509792623c54ffd4a61e044d3). Google supplies each task as a directory for Harbor. Follow the [dataset card](https://huggingface.co/datasets/google/physical-engineerings-last-exam) for individual access, attribution and permitted use. Keep the data private and use it only for permitted inference. Do not train, fine-tune or distill on it.

On 31 December 2026, an anonymous metadata comparison found 29 task directories under each of two revisions. Seven directories differed by file metadata. Matching task names alone cannot establish a matched comparison.

| Public metadata source | Hugging Face revision |
|---|---|
| [Kit roster at export](https://github.com/google-research/ple/blob/40357c967e22240509792623c54ffd4a61e044d3/eval/dev_set.yaml) | `b3857a3fea39a695e18f845d4a88f29442e96e75` |
| Hub main when checked | `a10b6d1b56534e2b029615b9df903e13d0a20ad7` |

No task body was used to obtain this count. The Hub returned `401 GatedRepo` for anonymous access. The Python `datasets` loader raised `DatasetNotFoundError`. Neither response is a measured zero.

1. After personal approval, configure an account read token privately for the kit. Keep credentials out of source, model inputs, command history and reports.
2. Use the [official runner](https://github.com/google-research/ple/blob/40357c967e22240509792623c54ffd4a61e044d3/eval/run.py#L838-L962) for the actual evaluation. Check the selected commit even when the network is unavailable. The runner may reuse a completed cache.
3. Read `tasks_repo` and `tasks_revision` from each run's `results.json`. Confirm the repository is `google/physical-engineerings-last-exam`. Keep different revisions in separate groups. A local `--tasks-dir` records a path and needs independent evidence of its contents. Never substitute the roster's export revision for an unknown one.
4. Compare only verified records. [The comparison code](tools/report.py) checks configuration within each run, between repeats and across arms. Review every exported task against its generating run before making a submission claim.

## Baseline limitations

- The original two-wire check can accept a reported drop just over a hard limit when the recomputed value is on the boundary. Check both values against the stated maximum.
- A force table can mix coordinate frames, and a distant unloaded station can hide a residual moment. Establish a common frame and check balance at the loaded stations.
- A unit written with a slash or a quoted folder heading can confuse output placement. Verify every destination before using a delivery.
- Confirm application state independently after an interrupted response. Do not infer that a write was safe to repeat from a missing reply.

Keep task material, logs, credentials and unverified outputs outside the repository. Use the pinned kit and authorized access for any future official evaluation. This software provides engineering checks on supported inputs. It cannot certify a real design.
