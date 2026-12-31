# Reviewing calculations in AxiomForge X

A value can pass a spreadsheet check and still come from the wrong row. This development branch gives the reviewer a short, explicit decision for a small class of calculations. The full worker remains available for larger projects. The checks below use synthetic projects and scripted local calls. They do not establish performance on PLE.

## Trace one decision

The [register test](tests/test_quantity_dispatch.py) requests energy from force and travel on one named item. The source includes two nearly identical identifiers. One has a leading zero. The requested record has an older approved issue, a current replacement and a later draft.

1. The [request reader](axiom/quantity_request.py) binds the source, requested item, equation, units, destination and format. It checks that every named file contributes a measurement. The [source resolver](axiom/checks/sources.py) uses issue status and explicit supersession to choose the current reading. A modification time cannot settle the choice.
2. The [project graph](axiom/project.py) records the calculation and its dependencies. A [second arithmetic reader](axiom/checks/arithmetic.py) evaluates the original field names before graph aliases can obscure a binding error. Both paths work with exact quantities, including fractions. For a typed review they must agree before rounding. The reviewer sees the selected measurements, expression and proposed line.
3. The test model issues a single empty `save_result` call. The [worker](harness.py) checks the source versions and confirms that the destination is still absent. The [transaction](axiom/repair.py) checks the proposed bytes, the staged file and the promoted file. The final review checks the sources again before confirming delivery.

A prose reply, an argument overriding the number or a batch of calls cannot approve that proposal. A reviewer can inspect the files with `show_tools` and `read_file`. Once all named sources have been seen in full, the worker can offer one fresh decision if the calculation, versions and format still match. [Expanding the menu](tests/test_quantity_obligation.py) retains the original numerical and file constraints. There is no implicit approval.

## Which evidence does each check add?

| Question | Evidence | Remaining limitation |
|---|---|---|
| Are these the requested observations? | Exact field names and record identity, governing issues, primary file reads and version checks | Incomplete metadata can leave authority unresolved. |
| Is the calculation consistent? | A separate expression parser, explicit dimensions and an exact comparison before display | The two arithmetic paths use the same unit registry. Both can agree on an unsuitable physical method. |
| Does the relationship make sense? | Selected physical checks, direction and balance tests for [named operations](tests/test_named_reductions.py), and [pairwise reduction](tests/test_lumped_elements.py) for ideal series or parallel groups | Unstated assumptions, mixed topologies and ambiguous instructions need further review. |
| Was the correct file delivered? | Requested path, preserved originals, staged and reopened bytes, exact decimal places and units | A read-back is an observation at a point in time. A later edit needs revalidation. |

The short path is restricted to guided policies C, D and E with no attached applications. It covers a single new text or Markdown output. Examples include an explicit equation, a unit conversion and the arithmetic mean of individually named readings. Spelled-out unit names are supported for bare numbers. A printed unit requires the exact symbol. The [approval checks](tests/test_approval_pair.py) distinguish an authorized calculation from an explicit stop or an unresolved decision. When two equally authoritative records must agree, a [second reader](tests/test_record_pair.py) extracts their values directly from the original bytes and compares them in common units. It rejects an extra field or a mismatched label. A stop acknowledgement needs separate model confirmation and preserved files.

## Why check a linked calculation again?

A calculation can feed both a table and a memo. Comparing those files with each other cannot detect a shared wrong intermediate value. The [derivation check](axiom/checks/derivations.py) compares the original graph, the current plan and an independent recalculation on each numerical dependency. A mismatch blocks publication. Unresolved arithmetic stays unknown. Only a successful calculation on the same operands, units and exact result can be reused. The proof belongs to one project. It cannot exempt new file bytes or new source revisions from inspection.

The [pump example](tests/test_repair_transfer_selective.py) changes both gauge readings by the same amount. The midpoint moves while their difference stays constant. The changed gauges require fresh checks. The downstream power and energy still have the same numerical inputs. The [proof tests](tests/test_derivations.py) also vary just one gauge so that those downstream values must change. The project report counts independent arithmetic evaluations separately from generation and file repairs. Policy B remains the general control.

## Reproduce locally

Use the [offline setup](README.md#start-offline) with CPython 3.12. Run from the repository root.

```bash
python -m pytest -q tests/test_quantity_dispatch.py tests/test_quantity_inspection.py tests/test_quantity_obligation.py
python -m pytest -q tests/test_arithmetic_review.py tests/test_derivations.py tests/test_named_reductions.py
python -m pytest -q tests/test_approval_pair.py tests/test_record_pair.py tests/test_released_result.py tests/test_repair_transfer_selective.py
```

These checks need no model key, weights, judge or dataset access. The worker never receives the private test oracle. Consult the [verification record](VERIFICATION.md) for the exact scope of previous runs. A new source revision needs its own acceptance and service results.
