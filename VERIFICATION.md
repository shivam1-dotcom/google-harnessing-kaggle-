# Checking AxiomForge X

The [baseline import](https://github.com/shivam1-dotcom/google-harnessing-kaggle-/commit/e73e7fef6dab52a33c885cf18d447cd17426fc74) has the same source tree as [the offline baseline](https://github.com/shivam1-dotcom/google-harnessing-kaggle-/commit/b08d9d11063a93e47fbe6e11dc73e8c823fa8ec2). These results describe that tree. The examples use invented inputs. No official task, grader, development export, sponsored inference or submission is represented here.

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

## Baseline limitations

- The original two-wire check can accept a reported drop just over a hard limit when the recomputed value is on the boundary. Check both values against the stated maximum.
- A force table can mix coordinate frames, and a distant unloaded station can hide a residual moment. Establish a common frame and check balance at the loaded stations.
- A unit written with a slash or a quoted folder heading can confuse output placement. Verify every destination before using a delivery.
- Confirm application state independently after an interrupted response. Do not infer that a write was safe to repeat from a missing reply.

Keep task material, logs, credentials and unverified outputs outside the repository. Use the pinned kit and authorized access for any future official evaluation. This software provides engineering checks on supported inputs. It cannot certify a real design.
