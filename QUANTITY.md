# Reviewing calculations in AxiomForge X

A value can pass a spreadsheet check and still come from the wrong row. This development branch gives the reviewer a short, explicit decision for a small class of calculations. The full worker remains available for larger projects. The checks below use synthetic projects and scripted local calls. They do not establish performance on PLE.

## Trace one decision

The [register test](tests/test_quantity_dispatch.py) requests energy from force and travel on one named item. The source includes two nearly identical identifiers. One has a leading zero. The requested record has an older approved issue, a current replacement and a later draft.

1. The [request reader](axiom/quantity_request.py) binds the source, requested item, equation, units, destination and format. It checks that every named file contributes a measurement. The [source resolver](axiom/checks/sources.py) uses issue status and explicit supersession to choose the current reading. A modification time cannot settle the choice.
2. The [project graph](axiom/project.py) records the calculation and its dependencies. A [second arithmetic reader](axiom/checks/arithmetic.py) evaluates the original field names before graph aliases can obscure a binding error. Both paths work with exact quantities, including fractions. This calculation requires agreement before rounding. The reviewer sees the selected measurements, expression and proposed line.
3. The test model issues a single empty `save_result` call. The [worker](harness.py) checks the source versions and confirms that the destination is still absent. The [transaction](axiom/repair.py) checks the proposed bytes, the staged file and the promoted file. The final review checks the sources again before confirming delivery.

A prose reply, an argument overriding the number or a batch of calls cannot approve that proposal. A reviewer can inspect the files with `show_tools` and `read_file`. Once all named sources have been seen in full, the worker can offer one fresh decision if the calculation, versions and format still match. [Expanding the menu](tests/test_quantity_obligation.py) retains the original numerical and file constraints. There is no implicit approval.

## What if two sources give the same value?

Suppose the width and height come from different files and both are 3 m. Swapping the records preserves the product of 9 m². Repeating the arithmetic cannot detect that error.

The [review record](axiom/checks/review_binding.py) retains the request, selected observations and file versions, the graph links used for repair, the calculation and its output. It compares these with the live project before and after the worker checks which earlier files to preserve. If the evidence changes while the worker waits, it stops before staging. A new proposal needs its own approval.

The closing audit adds the governing source IDs and keeps superseded readings as alternatives. A verified receipt requires those annotations, the approved output path and the digest of the reopened bytes. These comparisons check consistency within a task. The worker also reads the source files again to detect external edits. See the [equal input example](tests/test_review_binding.py) and [revision and save tests](tests/test_review_lineage.py).

The [closing review](tests/test_review_close.py) temporarily marks every record unconfirmed while it reopens files. It can compare the saved bytes during this step. A receipt stays unavailable until the source and output digests agree and the complete review finishes. Cancellation leaves the records unconfirmed.

## Can an omitted withdrawal notice change the decision?

Two named registers can agree on a measurement and give different publication states for the same issue. In a [linked example](tests/test_disputed_issue.py), one register approves a 6.5 m span and another withdraws that revision. The worker reads both records for the same field and asset even if the proposed plan cites only the older file. The graph retains the conflicting source IDs for the calculation, workbook and memo. Their shared 52 kN load is arithmetically consistent, but the source check returns UNKNOWN. The worker withholds the automatic correction and records the unresolved decision with both source references.

A [withdrawal log](tests/test_issue_notices.py) can dispute the release even if it omits the span itself. A named CSV, TSV, JSON or XLSX table must identify the same asset, the measurement by its Field or Measurement column, the revision and an adverse status. The graph retains the notice. It supplies no number, additional corroboration or replacement issue. An approval in that log cannot fill a missing span.

A different revision or a similar asset name cannot revoke a release. An unreadable or incomplete search remains unresolved. Notices without a clear field or revision still need human review.

## How can a correct spreadsheet total remain unresolved?

A formula can give the right answer while a reviewer cannot see a supporting value. In [the workbook test](tests/test_formula_visibility.py), the 52 kN load uses a 6.5 m span and two readings on another tab. Hiding either reading makes the total and its dependent reaction unresolved. A calculation on an unrelated visible column still passes. An incorrect total remains a failure.

The [saved-cell reader](axiom/checks/saved_results.py) records worksheet dimensions in the same pass as the physical number and cache checks. The formula evaluator propagates a visibility warning even when it reuses a previously calculated cell. Checks of [balances, required text and IDs](tests/test_audit_visibility.py) also examine the relevant headings, rows, units and frame columns. A hidden copy of a phrase cannot hide an otherwise visible occurrence.

These checks cover hidden tabs, rows, columns and zero-size dimensions. They do not establish how every style, filter or chart appears in a particular spreadsheet application.

## Does a directory listing count as evidence?

It can locate a source. A calculation still needs the file contents. The [directory reader](axiom/inventory.py) prioritizes visible files named in the brief, excludes forbidden paths and reports whether the scan was partial. Use `folder` to narrow the search and `find` for a literal path fragment. To request another page, keep the filters and pass the returned `next` as `start` along with the returned `sha256`. The stamp describes the search and file metadata. It cannot establish that file contents are unchanged.

The [worker test](tests/test_inventory_review.py) reads an 8 km route, searches across two pages of a 209-file directory and reads a speed of 16 m/s. A successful search preserves the first reading without counting as the second. The worker computes 8,000 / 16 = 500 seconds and reopens the review only after fresh reads confirm the proposal. One explicit approval saves the result. A different route of 3 km with the same file size and modification time invalidates the original decision. A failed page request ends that inspection. The ordinary tools remain available.

## Which evidence does each check add?

| Question | Evidence | Remaining limitation |
|---|---|---|
| Are these the requested observations? | Exact field names and record identity, governing issues, primary file reads and version checks | Incomplete metadata can leave authority unresolved. |
| Is the calculation consistent? | A separate expression parser, explicit dimensions and an exact comparison before display | The two arithmetic paths use the same unit registry. Both can agree on an unsuitable physical method. |
| Does the relationship make sense? | Selected physical checks, direction and balance tests for [named operations](tests/test_named_reductions.py), and [pairwise reduction](tests/test_lumped_elements.py) for ideal series or parallel groups | Unstated assumptions, mixed topologies and ambiguous instructions need further review. |
| Was the correct file delivered? | Requested path, preserved originals, staged and reopened bytes, exact decimal places and units | A read-back is an observation at a point in time. A later edit needs revalidation. |

The short path is restricted to guided policies C, D and E with no attached applications. It covers a single new text or Markdown output. Examples include an explicit equation, a unit conversion and the arithmetic mean of individually named readings. Spelled-out unit names are supported for bare numbers. A printed unit requires the exact symbol. The [approval checks](tests/test_approval_pair.py) distinguish an authorized calculation from an explicit stop or an unresolved decision. When two equally authoritative records must agree, a [second reader](tests/test_record_pair.py) extracts their values directly from the original bytes and compares them in common units. It rejects an extra field or a mismatched label. A stop acknowledgement needs separate model confirmation and preserved files.

## Which calculations can be checked?

The brief must specify the operation, measurements, output, unit and file format. The [language reader](axiom/quantity_language.py) can separate a list of inputs from a calculation and interpret an explicit formatting sentence. The original instruction still controls access and the permitted destination. A complete list of files takes precedence over a conjunction that could introduce another action.

Consider this small synthetic example.

```text
Read axes.txt. Find the distance between (ax, ay) and (bx, by).
Write the result in mm to distance.txt as a number and unit rounded to 3 decimal places.
```

If the two points are (0 m, 0 m) and (1 m, 100 cm), the proposed line is `1414.214 mm`. Three checks can reject it.

1. The [vector reader](axiom/vectors.py) binds the axes in order. Multiple files need the same explicit coordinate frame. A different reader checks the original lengths and dot product. Components of a resultant need an explicit perpendicular or Cartesian basis.
2. The [arithmetic evaluator](axiom/evidence.py) converts the squared distance into the display scale before testing the rounding midpoint with integers. The [second parser](axiom/checks/arithmetic.py) independently searches the squared intervals between possible displayed values. Both resolve a tie in favor of the even final digit.
3. A new version of either point invalidates the pending review. The [write tests](tests/test_vectors.py) change a source between review and save, and attempt a wrong manual write after expanding the tool menu.

An exact square root such as `sqrt(area)` for an area of 9 m² can feed another expression. A non-rational root needs an explicit number of decimal places and must be the outermost operation in a single scalar report. The graph records its display precision. No later calculation can consume that rounded result.

The [allocation checks](tests/test_allocations.py) reconstruct a total from equal shares and named deductions. The [profile checks](tests/test_profiles.py) recover an implied mean from an integrated quantity and the stated interval. A linear ramp needs explicit endpoints. Unspecified laws, unresolved roles or ambiguous units can still require manual analysis. The absence of a proposal never establishes that a project is safe or complete.

## What can be seen before choosing a method?

Suppose a task begins with `Read bench.txt.` and asks for the signed difference between two marks on a common datum. The file says `start: 91 cm` and `end: 91 cm`. On the ordinary guided path, the worker sees the task first. When it asks to read the entire file, the [read handler](axiom/source_note.py) keeps a file digest for the later save. This path requires one unresolved numeric text output and a single eligible, explicitly authorized source. A [worker test](tests/test_requested_read.py) checks the digest in the transaction journal and the zero in the saved file.

Set `AXIOM_SOURCE_NOTE=1` to try including a short observation with the first message. This experiment is disabled by default. It needs adequate time and the ordinary tool menu. A descriptive mention can trigger a reminder to check permission. Denied, conditional and unparsed records stay outside automatic observation. Tables need short distinct headers and complete numeric rows. The labels and values are untrusted data. The [opt-in tests](tests/test_source_note_worker.py) check which observations and reminders the model receives.

A transactional save checks the original bytes again. A change between staging and promotion breaks the dependency check. A change after saving leaves the result uncertain at final review. A complete, separate read before writing can replace the earlier observation. A search hit, partial page or batched read cannot. An unchanged input proves only that the worker had the same evidence. A free-form answer still needs a separate mathematical check.

The [destination parser](axiom/requirements.py) distinguishes an explicit numeric request for a quantity such as energy use from the instruction to use a file. It requires a complete instruction, a recognized unit and a numeric format for this exception. It also honors a later prohibition and keeps earlier input files protected.

## Does the remainder account for the whole amount?

A scale ticket shows 11 kg for a loaded container and 3,000 g for its tare. A proposed 8 kg of contents only passes if adding the tare back recovers the gross mass in common units. If the tare happens to be zero, simply copying the gross mass would give the same number. The [independent check](axiom/checks/remainder.py) perturbs the starting amount and the deduction on scratch copies and evaluates the proposed formula again. Both readings stay in their physical range.

```text
Read records.txt. Calculate the net mass from gross mass and tare mass.
Write the result in kg to result.txt as a number only.
```

The two printed labels in this example are `gross mass` and `tare mass`. A separate form allows an explicitly stated initial amount minus a withdrawal of mass, volume, length, energy or charge. In a linked calculation, the reviewer binds the printed roles to the same document and asset. A deduction larger than the original amount, a negative amount or a mismatched frame cannot establish the requested physical balance. An adjustment for a second container or an unstated loss needs another method.

Set `AXIOM_BALANCE_REVIEW=1` to try a guided preview for two explicit fields. It stays off by default. The preview shows both labels, the expression, units, exact result and proposed output. A single approval applies only to the displayed evidence and destination. [Read-back tests](tests/test_remainder_review.py) exercise changes after preview, including an equivalent measurement expressed in another unit.

```sh
python -m pytest -q tests/test_remainder.py tests/test_remainder_scope.py tests/test_remainder_review.py
```

## How much did the reading fall?

A feeder register gives the starting power as 2 kW and the final power as 1,850 W. A drop relative to the start is 7.5%. Dividing by the final value answers a different question.

```text
Read feeder.txt. Calculate the drop in power from inlet to outlet as a percentage of inlet. Write the result in % to loss.txt as a bare number.
```

With `inlet: 2 kW` and `outlet: 1850 W` on separate lines, the reviewer sees the two readings, direction, reference and expression before deciding whether to save `7.5`. The [independent check](axiom/relative.py) multiplies the start by the remaining fraction. It must recover exactly 1,850 W before display rounding. An increase uses the starting amount plus the stated gain. A request for signed percentage change still gives a negative answer for a fall.

The starting value must be positive. Reversed movements, incompatible units, mismatched references and ambiguous records get no automatic proposal. A stated scale of 0 to 100 also limits the answer to that interval. The [register tests](tests/test_relative_records.py) use near-identical asset identifiers and superseded rows. The [worker tests](tests/test_relative_delivery.py) check approval and the effect of an intervening edit that leaves the percentage unchanged.

## How does the constant-rate check work?

A meter reads `300 L/min` for `12 min 40 s`. The [mixed measurement reader](axiom/checks/mixed_units.py) obtains 760 seconds in two ways. It accumulates the components in order, then independently converts each component into the smallest printed unit and adds them. A repeated unit or a value that would carry into the preceding component requires inspection.

When the request states that the flow was constant throughout this interval, the delivered volume is 3,800 litres. The [physical check](axiom/checks/interval.py) binds the rate and time to the printed source roles. A dimensionally valid expression can still halve the volume. The [worked tests](tests/test_constant_rate.py) challenge that extra factor and check that the correct plan survives. The check also covers explicitly constant mass flow, speed, power and current over a complete interval. Changing rates, partial runs or additional terms need a different model.

## How can a mean be checked without assuming a constant rate?

With `AXIOM_MEAN_REVIEW=1`, the guided worker can review a single explicitly named physical mean. Leave it unset for the ordinary worker. A mean can describe readings that vary across a period, surface or material. A single instantaneous reading cannot replace it.

> Read motion.txt. Find the average speed. Write the result in m/s to result.txt as a number and unit.

Suppose the file says `distance: 2.1 km` and `elapsed time: 5 min`. The proposed calculation gives 7 m/s. The checker recovers the original 2,100 m from 300 seconds and the proposed speed. It also changes each measurement and both together on scratch copies. When the distance is zero, a nonzero probe distinguishes the correct method from a formula that always returns zero.

The same rule can solve for either input when the record explicitly names the mean. The total and the extent must describe the same measurement. A complete record can occupy one or two small text files. Each printed field and location must agree with the project index. The review shows both labels, the selected identity, the expression and the exact output line. It requires one explicit save decision. A later edit to either input invalidates that decision, even when the numbers remain equivalent.

The [supported definitions](axiom/mean_request.py) cover speed, power, current, volumetric and mass flow, three mass densities, contact pressure, tensile stress, heat flux and current density. Only named nonnegative magnitudes and positive extents are supported. A request for peak speed, a velocity inferred from distance, an ambiguous direction, extra observations, conflicting revisions or an unresolved condition stays with the ordinary tools. The [identity tests](tests/test_mean_review.py) and [worker tests](tests/test_mean_worker.py) use synthetic records. Model performance and unfamiliar instructions require separate evaluation.

## When does a column of times describe a duration?

The instruction and the table must agree. Consider this request.

> Read run.csv. Power is constant during each interval. Write total energy in Wh to used.txt as a bare number.

```csv
ID,Duration [min],Power [kW]
S2,6,2
S1,18,6
S01,12,4
```

The durations contribute 200, 1,800 and 800 Wh. The proposed file contains `2800` on one line. The [source reader](axiom/rate_history.py) binds both cells on each row to its identifier. A [second calculation](axiom/checks/rate_table.py) uses the elapsed time at each change in power and the size of the change. The review challenges every reading, including cases where equal readings can hide an omitted term.

Now change the instruction to “Power varies linearly between consecutive samples.” Replace `Duration [min]` with `Time [min]` and the three entries with 5, 11 and 29. The same readings now span 24 minutes. There is no observation before minute five. The two trapezoids contribute 400 and 1,500 Wh, so the file should contain `1900`. The worker independently weights the three samples by the half-spans next to them.

Both methods require a single plain CSV or TSV with two to eight identified rows, units on both measured columns and nonnegative rates. Sample times must increase in the supplied order. Each interval duration must be positive. The same rules cover flow, mass flow, speed and current. A missing row from a stated count, an ambiguous time basis or a duplicate identifier blocks this proposal. The [delivery tests](tests/test_history_delivery.py) exercise approval, inspection, changes to the source version and the final read-back in the guided workflow.

## What if the worker writes the value directly?

For a clear request for one numeric line in a single text or Markdown file, policies C, D and E check the [line format](axiom/checks/numeric_format.py) on manual and linked writes. A bare number excludes units and captions. If the instruction requests a number and unit with a known symbol, use one space followed by that exact symbol. The worker checks an explicit decimal-place count and accepts a final LF, CRLF or no line ending. The format check alone cannot establish that the answer is correct. A separate calculation can reject a well-formed line with the wrong value.

## What if a result depends on several equations?

The short review accepts two to six connected equations with explicit names. Here is one synthetic job.

```text
Read inputs.txt.
Calculate power = voltage * current in W.
Compute energy = power * duration.
Write energy in Wh to answer.txt as a number and unit rounded to 2 decimal places.
```

A reading of 12 V and a current of 250 mA give 3 W. Over 90 minutes this gives `4.50 Wh`. The [plan](axiom/calculation_steps.py) puts each named value in the evidence graph with its own equation and unit. The review shows both calculations. The [second reading](axiom/checks/steps.py) checks the original operand order independently of the assigned graph names and recomputes each step before comparing the final display. Both paths use the same unit registry. The worker cannot establish whether the supplied power equation suits an actual device.

Name a unit on each intermediate. Only the final value can round. Missing operands, circular definitions, inconsistent units and unrelated calculations require a different plan. The [branched area test](tests/test_step_repair.py) changes one or both ends of a measurement. Moving both marks by the same distance leaves the span unchanged. D and E can then reuse downstream numerical results during correction. The old file approval still expires. The worker requires a fresh reading and approval even if the number will be identical.

[File delivery tests](tests/test_step_delivery.py) use temporary files. They cover separate meter and time records, similar asset names, an intervening revision and an explicit decision to inspect more evidence.

## Who chooses the equation?

If the project supplies a reversible equality, the [equation reader](axiom/equations.py) can isolate one unknown. Consider `work = force * x` with 100 J and 3 kN. The exact distance is one thirtieth of a metre. A [second calculation](tests/test_equations.py) substitutes that exact distance back into the supplied equality before rounding the line to `33.33 mm`. A zero coefficient can destroy uniqueness. Multiple occurrences of the unknown can also defeat this restricted solver.

The [optional proposal](axiom/calculation_draft.py) covers a small set of named measurements, a single destination, clear permission and enough time for review. Conflicting revisions, conditional instructions and applications require the full workflow. At most one draft sequence can start per session.

Set `AXIOM_RECOVERY_DRAFT=1` to try a calculation review after two replies with no tool action, or when the worker would otherwise stop after [repeated reads](tests/test_read_recovery.py). The latter requires an uninterrupted sequence of single, successful, complete reads, every declared input and at least one repeated observation. A filtered view, a batch of calls or a version change closes that path. This experiment is [off by default](tests/test_optional_recovery.py). The worker still records repeated reads. The switch does not enable the first-turn experiment or affect direct calculation requests.

Set `AXIOM_EARLY_DRAFT=1` to try the same calculation review before the first reply on a qualifying project. This experiment is disabled by default. It applies to the guided interface under C, D or E. A direct calculation still has priority. Any earlier source observation must refer to the same destination and match the version read for the draft. The worker can select `show_tools` to return to the ordinary task. See the [first-turn checks](tests/test_first_draft.py) for the review sequence, unchanged files on refusal and return to the full menu.

The first request asks the model to propose a symbolic expression. A fresh request gives the same model the original instruction, names and units, withholding the first formula, the extracted readings and the earlier conversation. The [comparison](axiom/checks/variation.py) checks exact agreement on the actual readings and on two sets of changed inputs. It varies each input separately in each set and requires a response. Artificial readings stay out of the deliverable.

The [spring example](tests/test_calculation_draft.py) uses a rate of 20 N/m and a displacement of 500 mm from the unloaded position. The formulas `springRate * travel**2 / 2` and `0.5 * springRate * travel * travel` give 2.5 J. Both generations can still omit the same factor. The reviewer sees both expressions and has to approve the save separately. A file can pass these checks while the physical interpretation remains wrong.

## Why check a linked calculation again?

A calculation can feed both a table and a memo. Comparing those files with each other cannot detect a shared wrong intermediate value. The [derivation check](axiom/checks/derivations.py) compares the original graph, the current plan and an independent recalculation on each numerical dependency. A mismatch blocks publication. Unresolved arithmetic stays unknown. Only a successful calculation on the same operands, units and exact result can be reused. The proof belongs to one project. It cannot exempt new file bytes or new source revisions from inspection.

The [pump example](tests/test_repair_transfer_selective.py) changes both gauge readings by the same amount. The midpoint moves while their difference stays constant. The changed gauges require fresh checks. The downstream power and energy still have the same numerical inputs. The [proof tests](tests/test_derivations.py) also vary just one gauge so that those downstream values must change. The project report counts independent arithmetic evaluations separately from generation and file repairs. Policy B remains the general control.

## When can force balance miss an error?

The [point-load test](tests/test_point_load.py) starts with a 14 kN downward load on a simply supported 8 m beam. The problem explicitly excludes beam weight. The first register puts the load 2 m from the left support. A superseding issue moves it to 3 m. The two reactions still sum to 14 kN in both cases.

The [evidence resolver](axiom/checks/sources.py) reads the governing CSV issue. The [physical check](axiom/checks/point_load.py) uses the printed distance origin and a separate [force and moment calculation](axiom/checks/statics.py). A method that always splits the load in the original proportion will fail on changed positions even if the original answers are exact. The position probes stay inside the span, including when the original load sits directly over a support.

On revision, the right reaction increases from 3.5 to 5.25 kN and the left falls from 10,500 to 8,750 N. The [repair](axiom/repair.py) updates the table and note together. The registered span stays at 8 m. Policy E keeps its separate file unchanged. A new distance beyond the span blocks the correction. The last saved bytes remain available and the unresolved revision still needs attention. This check requires a single downward point load and unambiguous geometry. Other loading conditions require their own justification.

## Reproduce locally

Use the [offline setup](README.md#start-offline) with CPython 3.12. Run from the repository root.

```bash
python -m pytest -q tests/test_review_binding.py tests/test_review_lineage.py tests/test_review_close.py
python -m pytest -q tests/test_relative_change.py tests/test_relative_records.py tests/test_relative_delivery.py
python -m pytest -q tests/test_requested_read.py tests/test_source_note.py tests/test_source_note_worker.py
python -m pytest -q tests/test_initial_reads.py tests/test_read_history.py tests/test_read_recovery.py tests/test_first_draft.py
python -m pytest -q tests/test_rate_tables.py tests/test_history_checks.py tests/test_history_delivery.py
python -m pytest -q tests/test_numeric_format.py tests/test_numeric_delivery.py
python -m pytest -q tests/test_quantity_dispatch.py tests/test_quantity_inspection.py tests/test_quantity_obligation.py
python -m pytest -q tests/test_arithmetic_review.py tests/test_derivations.py tests/test_named_reductions.py
python -m pytest -q tests/test_approval_pair.py tests/test_record_pair.py tests/test_released_result.py tests/test_repair_transfer_selective.py
python -m pytest -q tests/test_quantity_language.py tests/test_allocations.py tests/test_profiles.py
python -m pytest -q tests/test_exact_root.py tests/test_root_reporting.py tests/test_vectors.py
python -m pytest -q tests/test_equations.py tests/test_factored_units.py tests/test_compound_dimensions.py
python -m pytest -q tests/test_quantity_formats.py tests/test_calculation_draft.py tests/test_point_load.py
python -m pytest -q tests/test_inventory.py tests/test_inventory_review.py tests/test_source_exclusions.py
python -m pytest -q tests/test_recorded_share.py tests/test_support_result.py tests/test_shared_terms.py
python -m pytest -q tests/test_source_note.py tests/test_source_note_worker.py tests/test_resource_use.py
python -m pytest -q tests/test_mixed_units.py tests/test_constant_rate.py tests/test_interval_evidence.py
python -m pytest -q tests/test_calculation_steps.py tests/test_step_evidence.py tests/test_step_repair.py tests/test_step_delivery.py
```

These checks need no model key, weights, judge or dataset access. The worker never receives the private test oracle. Consult the [verification record](VERIFICATION.md) for the exact scope of previous runs. A new source revision needs its own acceptance and service results.
