# AxiomForge X

**Experimental integration branch.** [Trace a decision](QUANTITY.md) from directory discovery and a governing record through independent recalculation and a verified save. The platform results in the verification guide apply to their named revisions.

A single-worker harness for [Physical-Engineering’s Last Exam](https://github.com/google-research/ple/tree/40357c967e22240509792623c54ffd4a61e044d3). It looks for an error that ordinary reconciliation can miss. A calculation, a consistent workbook and a convincing memo can all depend on the same superseded drawing.

**Development source.** The default policy has been exercised on artificial projects. The model in [submission.yaml](submission.yaml) is a proposed deployment. A passing local test establishes software behavior only. No official run, usable task export, professional sign-off, prize eligibility or sponsored-model test is implied.

**Try the [worked integration test](tests/test_integrated_delivery.py).** One revised measurement changes a schedule, workbook, report, drawing, model and memo before an application edit. The [verification guide](VERIFICATION.md) covers reproduction, policy comparisons and remaining failure cases.

**Current checks.** The [Windows and Linux verification guide](VERIFICATION.md#reproduce-the-12000-test-run) covers the same 12,000 software tests on both systems at commit 5620bac. It records the two local model checks separately. See the [offline operator guide](OPERATOR.md) before reviewing any private result. No PLE task has been attempted here.

## Start offline

Use Git, uv and CPython 3.12 on a CPU. Keep the entry, the **unmodified** [kit at `40357c9`](https://github.com/google-research/ple/tree/40357c967e22240509792623c54ffd4a61e044d3) and a private output directory as siblings named `axiomforge-x`, `ple` and `work`. The pure test suite needs no dataset, model, secrets or kit checkout. Several diagnostics require the pinned kit to read the actual configuration parser, protocol and public roster. Keep gated inputs out of CI.

From the entry root, create an isolated operator environment. The two uv commands below require a populated local cache. On another host, provision the exact dependencies first using an authorized package source.

```powershell
uv venv --offline --python 3.12 ../work/operator
uv pip sync --offline --python ../work/operator/Scripts/python.exe requirements-dev.txt
$env:Path = (Resolve-Path ../work/operator/Scripts).Path + ";" + $env:Path
```

On Linux the corresponding commands are

```bash
uv venv --offline --python 3.12 ../work/operator
uv pip sync --offline --python ../work/operator/bin/python requirements-dev.txt
. ../work/operator/bin/activate
```

Run the following commands individually. Use fresh output paths for each study. Experiments record the source revision and insist on a clean Git checkout.

```bash
python -m tools test
python -m tools synthetic
python -m tools demo --output ../work/example-01
python -m tools transfer --seed 610419 --output ../work/transfer-01
python -m tools experiment --arms B C D E --output ../work/matched-01
python -m tools stress --output ../work/scheduling-01
python -m tools doctor --offline
python -m tools contract
python -m tools release-check --source-only
```

- `test` runs all unit, fault and integration tests. `synthetic` runs the end-to-end, mutation and bridge subset. Both accept `--junit ../work/results.xml`. The simulator launches the production entry on loopback, streams scripted HTTP replies, acts as an evaluator over WebSocket and checks the resulting storage. It has no API key requirement.
- `demo` saves the original evidence, the first and corrected files and `trace.json`. Compare the workbooks and memos. Both versions balance. Only one agrees with the explicitly governing issue. Confirm that the unrelated note retained its digest.
- `transfer` alternates two policies over the same generated inputs in memory. Inspect `design.json`, `trials.jsonl` and `summary.json`. A run fails if a protected file changes or a final reading fails the oracle. A new seed changes numbers within the same templates.
- `experiment` compares the configured arms over loopback with identical scripted initial drafts. The scripted reviewer supplies no new evidence. It cannot measure the ability of a real reviewer. `stress` tests fixed and adaptive ordering when hints align with, fail to predict or contradict planted defects. Neither test estimates a competition score.
- `doctor --offline` checks local dependencies. `contract` exercises the kit's real model-environment and protocol functions with a fake HTTP service, including deployment name, effort request, tool IDs and opaque continuation fields. `release-check --source-only` inspects committed blobs and runs the kit artifact reader even if there are no exports. Its success is confined to source checks.

## How the three engines work

`serve.py` starts the shared `taskbridge.py` WebSocket implementation. `harness.Worker` owns a fresh task session, tool catalog, application previews, budget and gateway. One injected deployment handles all generated text and tool calls. The entry has no test-mode switch, data lookup, secondary model or runtime dependency on operator tools.

The model adapter validates the entire streamed choice before tool dispatch. It assembles split arguments, retains opaque continuation metadata and accepts a final argument fragment together with its completion marker. Contradictory markers, a name change on a stable tool ID or further generated content after termination invalidate the turn. The worker still accounts for trailing usage. A generation that runs out of output space may be replaced with a shorter fresh request. No operation is executed from the truncated prefix.

1. **Evidence and requirements.** `axiom/requirements.py` records possible destinations and separates inputs, constraints, application requests and uncertain paths. `axiom/evidence.py` stores task-local sources, quantities, calculations, checks and deliveries with reverse dependencies. Arithmetic uses a restricted expression tree, exact ratios of decimal readings and dimensional conversion. The controller rejects circular calculations and incompatible units. A single primary document can feed many answers without becoming multiple independent sources.
2. **Verification.** `linked_outputs` saves and reopens a useful first version before automatic source adjudication. `axiom/checks/` reads explicit row, field, sheet, page or document locators without receiving the draft value as an answer. It looks for linked successors and conflicting authority and exposes missing evidence as uncertainty. Approval relationships take precedence over filenames. Deterministic checks compare actual saved bytes, reopened contents, physical invariants and selected claims. Keep PASS, FAIL, UNKNOWN and NOT_APPLICABLE distinct.
3. **Allocation and repair.** `axiom/control.py` tracks time, calls, inclusive usage and reserved unreported attempts. `axiom/project.py` finds the affected descendants and re-evaluates their calculations. `axiom/repair.py` journals staging, digest checks, replacement, final read-back and recovery. The task helper uses sibling temporary files and atomic replacement per file. The worker prepares up to four independent files at once. The task helper verifies backups and compares source and sibling digests before and after the ordered replacement. Recovery across several files is best effort under interruption. An unconfirmed application change is reconciled through reads and is never automatically replayed.

| `AXIOM_POLICY` | Evidence review | Regeneration during automatic repair |
| --- | --- | --- |
| B | Fresh generic review with file reopening | Only on a corroborated proposal |
| C | Independent, fixed order | Full linked project |
| D | Independent, risk ordered | Affected descendants |
| E, default | Independent, fixed order | Affected descendants |

D is experimental. Suppose readings with two source references mostly agree with the proposed calculation, while readings with one reference repeatedly disagree. After each independent check, [the scheduler](axiom/control.py) adjusts the order for comparable readings left in this scan. Repeated evidence and unresolved checks add no votes. It discards the counts at the end of the scan. These [ranking weights](tests/test_source_feedback.py) are heuristics and can still direct scarce time to the wrong inputs.

The reviewer checks every required source and returns decisions in plan order. The default E keeps the plan order during reading too. On every arm a reviewer can request `review_inputs` and propose a change with primary evidence. A proposal alone cannot authorize replacement.

## Working from evidence

A deliverable starts at the assigned working directory. “In the task folder” refers to that directory. An explicit subfolder such as `issue/`, a quoted folder name or a directory heading qualifies the named files within its scope. The worker checks the destination against the instruction and preserves existing inputs. Use fully qualified paths for repeated names. A directory heading never grants general write access.

`AXIOM_INTERFACE` controls the opening tool menu independently of the review policy. The default `guided` setting can show a smaller menu for a single named application reading, a register selection, a compact engineering schedule or a discrepancy report. `show_tools` expands the catalog within the same task. `full` starts with all ordinary tools. Unsupported layouts remain available to the general worker. A limited menu does not change file permissions.

Exact literal lookups use manual entry with a check against the underlying records. The optional `AXIOM_FIELD_REVIEW=1` approval menu and its early receipt are disabled by default. For a single explicit register and literal target, the worker can also enforce exact-match and agreement conditions. A file can be withheld as a verified result only if the instruction covers that outcome and a fresh reading establishes the condition. Incomplete evidence remains unresolved. These checks do not execute an approval on the worker's behalf.

A supported conversion from an explicit primary value and printed unit to one requested unit can offer a separate `save_field` preview. Its approval checks the source, the absence of an existing destination and the actual saved number. Switching to general tools keeps the measurement constraint. A conflict or an existing destination can prevent a new delivery. Keep the original intact and explain the unresolved condition.

- **Selecting records.** `table_rows` returns exact, case-sensitive IDs and 1-based data record numbers. It reports missing and repeated IDs, retaining printed issue and unit metadata. On an explicit literal-copy request, supply `save_to` and all column names in order, including the ID. The new CSV or TSV is bound to the source digest. Its fields are reopened and checked in sequence. This shortcut refuses duplicate hits, conversions, formula-like data and nontext Excel cells. For calculations, omit `save_to`. Conditional no-file rules are enforced automatically only for supported explicit ID lists and hold clauses.
- **Keeping ordered observations.** A request for one value per line from two or three named sources can bind the specified list order or its explicit reverse. Supported inputs include headers in delimited registers and short uniform logs with an identifier, field name and literal value on each line. A mixed example can use one row from a CSV and one matching line from a log. The worker proposes the lines. Each value must match its own source in sequence, including repeated values and leading zeros. The checker keeps each source version and its evidence links. Ambiguous fields, incomplete records and unclear ordering require manual inspection.
- **Checking methods.** A supported `fill_table` request accepts symbolic expressions over source variables. The controller checks dimensions and independently challenges selected physical relationships, including defined rectangular quantities, reactions under a full-span uniform load and changes under a single linear ramp starting from zero. It perturbs a governing input in memory to expose accidental agreement. If the loaded length is unspecified, a conditional full-span calculation requires an explicit choice and disclosure. An unsuitable assumption calls for the general worker. A rejected `linked_outputs` method can offer `revise_formula` for one uncommitted expression. Only the worker can choose a replacement. All ordinary checks still apply. For a single identified rectangular footprint, each governing dimension must be positive, including on later revisions. The general linked calculator can recognize the roles from the actual primary selectors. Two negative measurements can give a positive product and still invalidate the model. Signed coordinate differences, openings and sloping surfaces require separate evidence.
- **Reviewing a series.** Use `check_table` with `linear_accumulation`, the exact ordered sample IDs and printed units for `x`, `rate` and `total`. Each adjacent change in total must equal the integral of the signed linear rate on that interval. This test requires increasing coordinates and a common spatial frame where applicable. It cannot prove the initial datum or that linear interpolation is appropriate. `two_support_actions` checks forces and moments with a point load, a signed linear distribution and an applied couple.
- **Handling uncertainty.** If two applicable issues disagree without a governing link, the worker may get a proposed discrepancy report. `save_discrepancy` requires an explicit call and rechecks both versions. For named application reads, a restricted verbatim transfer requires an affirmative instruction and actual observed data. More complex transformations require the worker. Supported file conditions are checked before a query, and conflicting repeated readings can block publication.

These checks cover supported formats, roles and statements. A missing match can mean that only a structural file check ran. Use explicit locators, named engineering checks and task-side verification for other cases. Inspect `session_state` for unresolved findings, original references and saved versions after context compression.

### What a passing check means

For a linked computation, give each governing input an explicit primary locator and its printed unit. When a second identity refers to downstream terms, those terms must have an independent calculation route. Suppose a draft finds a beam load and uses two reactions to check it. If both reactions merely copy parts of that same draft answer, their sum cannot independently establish the load. The graph follows the alternative expressions back to their roots and rejects an unresolved cycle.

When a single recognized physical relation fails before writing, the worker holds its affected paths if all governing inputs have readings and the relation needs no added assumption. A plain text edit or a renamed result cannot remove that requirement. Use `linked_outputs` to check and commit the corrected calculation. General commands resume once all such holds clear. Evidence readers and transactional writes for unrelated files stay available. A new file that passes only a structural test still needs evidence for its engineering content.

| Evidence type | Additional check | Remaining limit |
| --- | --- | --- |
| Primary cell | Check the row identity, issue status, unit and conflicting observations around the selected address | A number at the right address does not establish precedence |
| Word measurement | Read visible supported body content and applicable header or footer parts through the document relationships | This independent reader cannot establish the contents of a drawing or a rendered page |
| Workbook formula or numerical result | Recalculate linked cells, check saved intermediate answers and compare the original digit strings with the spreadsheet reader’s values | A stable result may survive rounding under an explicit tolerance. A change in the decision stays unresolved. A rounded primary reading cannot justify an automatic repair |
| Required report text | Check supported visible Word content or corroborate a required PDF phrase on its specified page | Embedded text alone cannot prove the appearance, correctness or completeness of a figure |
| Read-only file review | Reopen the named input and repeat the retained check even after a broader request | Review permission gives no right to issue or replace the file |
| Final delivery | Reopen actual files, replay retained obligations and compare observed versions again | The transport cannot guarantee that a later writer leaves those versions unchanged |

## What happens if another writer edits a file?

The [transaction helper](axiom/io.py) stages a complete file beside each destination. When the destination must be new, it links the staged file to the final name. An existing name makes this step fail. The two names refer to the same file until cleanup removes the temporary name. The helper needs a filesystem that supports hard links in the destination directory. If it cannot create a link, it stops without replacing the destination.

Before publishing, the helper stores a private record of the destination, prior and proposed digests, device, file ID and modification time. It checks the saved version against that record. If an acknowledgment or a file check fails, recovery handles each member independently. A different file with identical bytes no longer qualifies for restoration solely because it has the expected digest. A missing record leaves the affected output unconfirmed. Recovery still tries the remaining members.

If any original cannot be confirmed, the worker names the affected group and holds further saves to those paths for the rest of the session. Reopen the files and reconcile them with the current source and the independent edit. This warning survives failure of the first save. It does not require the project to have been registered successfully.

This protocol is optimistic. Another writer can still change an existing file between a check and replacement or deletion. Filesystem identifiers can be reused, and a crash can leave a partial set. The [creation and recovery tests](tests/test_first_create.py) exercise a competing first save, identical file contents and a lost acknowledgment. The [disk tests](tests/test_independent_edits.py) cover edits during a copy, lost backups, independent changes and repeated restoration. The [worker tests](tests/test_recovery_delivery.py) insert a separate revision after an actual temporary file update.

When every proposed file already matches, the [transaction](axiom/repair.py) checks the inputs and then the outputs in groups of at most four. It checks the decision again before returning. This path records no new delivery. A validation callback can reject a file set. It cannot change the proposed bytes. See the [interruption and snapshot tests](tests/test_unchanged_transaction.py).

## What gets checked in an editable workbook?

A linked calculation can use a rational square root, including `sqrt(x**2 + y**2)` for orthogonal components. The [worksheet writer](axiom/worksheet.py) preserves cell references, unit conversions and the square root. Other cells can refer to that result. The [file test](tests/test_workbook_span.py) revises the components from 3 and 4 metres to 5 and 12 metres, then reopens the workbook and accompanying memo. The length changes from 5 to 13 metres and the separate datum stays at 9 metres.

The [independent reader](axiom/checks/formulas.py) checks the supplied method and follows the actual cell dependencies. It evaluates a bounded subset including `ABS`, `SQRT`, percent and integer powers from −12 to 12. The [Excel precedence rules](https://support.microsoft.com/en-us/excel/calculation-operators-and-precedence-in-excel) place negation before percent and percent before powers. For example, `=-2^2` gives 4 while `=-(2^2)` gives −4. A [negative square root](https://support.microsoft.com/en-us/excel/functions/sqrt-function) fails. A root without a rational result, an unsupported expression or a possible floating point discrepancy stays unverified. The writer accepts a smaller input language than the reader.

The worker does not launch a spreadsheet application. Saved expressions, cached values and a second numerical calculation each provide different evidence. See the [boundary tests](tests/test_workbook_boundaries.py) for uncertain inputs, distinct worksheet names and live file creation.

## When does schedule approval expire?

The worker shows the ordered rows, resolved observations, formulas and results before offering `approve_schedule`. The [approval check](axiom/checks/schedule_approval.py) ties that view to the row identifiers, unit conversions, physical relations, calculation graph and destination layouts. A report that cites revisions must include the same issues the source reader identified.

Approval covers one set of files and source versions. A revision that arrives during the first save can cause the transaction to stop. A later revision, even with an identical total, requires a new review. The worker keeps the approved output and reports the discrepancy. This restriction applies to an accepted preview. An explicit method supplied by the worker still uses the ordinary source audit and dependency repair path.

The [revision tests](tests/test_schedule_revision.py) change a real register just after a file group is delivered. They include a change from 3.6 W to 7.2 W and a change to both operands which leaves the product at 3.6 W. Neither edit carries the original approval forward.

## How does a register establish a physical condition?

A file named `peak.csv` can contain steady measurements. Before matching an equation, the worker resolves the declared paths against the [task directory](tests/test_location_terms.py) and removes those path tokens from the text used to identify physical conditions. The complete instruction still determines which files the worker may read and write. A real qualification such as “peak current” remains in force.

A row instruction describes how to present the results. It gives no evidence that a row represents multiple solids. For a [uniform rectangular solid](tests/test_record_layout.py), a request for its plan area can support an independent area and volume check. Cutouts, bevels and ambiguous references can prevent that check. At a [single fully open duct section](tests/test_engineering_terms.py), the internal dimensions and uniform normal speed can establish instantaneous flow. That observation alone cannot establish the volume delivered over a shift.

## Can the worker approve an editable schedule?

Set `AXIOM_SHEET_REVIEW=1` to try this option in the guided schedule interface. The default path asks the worker to supply the equations. An eligible [preview](axiom/checks/schedule_sheet.py) shows the worksheet headers, ordered rows and actual formulas alongside the results. Each formula must use the intended cells on its own row. The checker tests the original measurements and two substitutions that make equal-looking inputs distinguishable.

A preview writes nothing. The worker can approve it, supply a different method or return to the full tools. The [delivery tests](tests/test_worksheet_delivery.py) exercise the choices on disk, including a register change after approval and a destination created by another writer. The usual checks still apply to the stored tables, worksheet formulas and governing versions.

## What if the delivery is suspended?

A final instruction to leave every file unchanged can require a short acknowledgement instead of the earlier deliverables. For a [conditional stop](axiom/checks/suspension.py), the worker compares approved measurements for the same field and record in two named registers. It checks units, frames, revision links and supersession. Equivalent readings in metres and millimetres agree. An unreadable or ambiguous input cannot establish a conflict.

The worker can explicitly confirm the hold. It rereads the evidence and every destination, including files originally absent. A change invalidates the acknowledgement even when the displayed number has stayed constant. The [disk checks](tests/test_suspension_wire.py) cover changed sources and a new file created by a different writer.

## Verification boundaries

Use `read_file` to navigate a complete task file. An optional `find` argument searches for a literal, case-sensitive substring on the chosen sheet, PDF page or decoded document. Text positions count Unicode characters from one. Tabular positions count rows from one, including the header and skipping completely blank CSV records. Follow `next` with the same query, `start` set to the returned number and `sha256` set to the prior digest. A different file version rejects that continuation. `session_state` retains the 24 most recent read locators. Each request fetches a complete protocol response. Files too large for the relay need task-side tools.

A missing match on an extracted page says nothing about drawings, unexamined pages or OCR. Check `partial_rows`, `omitted_sheets`, `formula_cells` and `next` before relying on a table. The Word browsing preview reads paragraphs followed by table cells and omits headers, drawings and footers. Use the original file and an independent source check for a governing number. Search hits alone never authorize a repair.

- If a route leads to a single JSON reading, include a printed station or equipment identifier in `match`. An array index alone cannot authorize moving to a different issue. A conflicting unit scale, changed dimension or missing member of a coupled calculation can require review. If a corrected difference stays exactly the same, the selective worker skips unchanged descendants while keeping their files in the transaction checks.
- For a supported measurement the independent reader considers all eligible named inputs as a group. It can match records in CSV, TSV, JSON and XLSX and look for the same identified entity in labelled text, Word and PDF inputs. A previously omitted replacement needs a printed link to the earlier issue. Missing authority, conflicting active records or a partial search leave the result unresolved. The project read limit is 32,000,000 bytes, with at most 64 observations in one decision. The scheduler applies its limit to groups of optional checks. Required reads retain priority. Use explicit primary locators for complex layouts.
- A labelled PDF search can inspect up to 256 pages when the task permits whole-document reading. A page restriction prevents an automatic whole-document search. Within a task the worker rereads the source bytes and can reuse the extraction for a matching digest and request. The cache holds at most 128 entries and 2 MiB of serialized evidence. A new task starts empty.

- The linked renderer handles rectangular CSV, TSV and XLSX outputs, text, JSON, Markdown and DOCX with explicit variable slots. It also supports ZIP packages. `verify_claim` and `check_table` can recheck independently authored outputs. A formula string or cached spreadsheet value is insufficient. Selected A1 references, basic arithmetic and rectangular `SUM`, `MIN`, `MAX` and `AVERAGE` ranges are recomputed from typed cells. `SUMPRODUCT` accepts two ranges with the same row and column counts, such as `=SUMPRODUCT(B2:B9,C2:C9)`. Every entry must be numeric, even for extrema or zero weights. Incomplete evidence, unequal shapes, array expressions and optional arguments are unsupported. The calculation may refer to other sheets in the same workbook, for example `=SUM('Costs Q1'!C2:C5)`. All visited sheets share a cell budget. Linked workbooks, 3D ranges and macros remain unsupported. An expected formula guards its own references. Supply separate obligations for critical intermediate formulas, since a changed intermediate can yield the same number. For example, give `verify_file` the sheet and `formulas` map `{"D4":{"range":"D2:D3","value":6.5},"D5":{"expression":"=D4*(1+0.10)","value":7.15,"tolerance":0.000001}}`. Unsupported formulas stay unresolved. Never rely on this bounded checker as a general Excel calculation engine.
- Input readers support bounded table and document extraction. A repeated row needs identifiable, unambiguous provenance. Unsupported units, unresolvable revisions, a missing required observation, truncated data or an unverified frame must remain open. Coverage depends on supplied selectors and the available evidence. File existence cannot certify engineering correctness.
- Structural force and moment balance, rectangular clearance, two-wire resistive voltage drop, sensible heat and mass balance require applicable assumptions, declared columns and units. IFC and DXF use native parsers. Sampled meshes and boxes identify candidates for further checks. They cannot prove absence of clash. PDF page crops and PNG or JPEG images reach the model as image data. No live vision performance has been measured.
- Use `check_table` with `balanced_three_phase` only for an explicitly specified sinusoidal, balanced, lagging load exercise. Give the circuit IDs, phase count, total active power, line-to-line nominal voltage, power factor, line current, one-way length, series resistance and reactance per length, projected voltage drop, percentage limit, capacity and reduction factor. Current and projected drop are derived independently of the saved current. Both the saved and derived magnitudes must meet the supplied bounds. Display tolerance cannot relax them. No code rule or load assumption is inferred.
- For site containment, set `inspect_cad.setbacks` to a list of up to 12 objects with `boundary` and `footprint` DXF handles and `minimum_m`. The direction matters. Each outline must be a closed, simple, straight-edged model-space LWPOLYLINE with 3 to 256 vertices, in a common horizontal plane with supported declared units. The test checks every edge against concavities and compares the closest approach to the supplied distance. At a zero minimum the footprint may touch the boundary but cannot cross outside. Curves, widths, mixed elevations and uncertain frames stay unresolved.
- Rechecking CAD always starts from supplied or freshly read bytes. Within one worker only, a completed all-pass native result may be reused for the same path, content digest and complete request. The worker stores at most 12 such reports, with a combined serialized budget of 1 MB. A changed file or threshold requires its own verification. Unknown and failed results are retried when requested again.
- For a known IFC pair, set `inspect_cad.clearances` to a list of up to 12 objects containing the actual `first` and `second` element GUIDs and a project-specified `minimum_m`. This selects those elements even outside the preview sample. Each must be a single, upright, straight rectangular extrusion in one shared model context. The verifier checks the profile, scale, depth and closure of the world-space mesh, then measures horizontal and vertical separation. Confirmed interior overlap fails even for a zero minimum. Contact or equality within the resolution band stays unresolved unless already short of the minimum. Openings, curved or sloping solids and unresolved frames have no automatic clearance verdict. Each check covers only the specified pair in this version of the file.
- `bash` runs in the **evaluator's isolated task environment**. Use it for specialized tools, generate files in task scratch, then use `publish_files` and explicit checks. Only writes through the transaction path receive journal protection. Command screening is a guardrail. The isolation, credential separation and outbound restrictions of the official runner are required. Never connect the bridge to a general-purpose host shell.
- An extracted display value or a file digest can support one check without establishing every requirement. If a retained check fails, a subsequent general file check cannot clear that failure. The final response reports the unresolved review.
- The controller uses bounded inputs and archives. A large file may need a focused task-side query. A missing parser, an unverified file or an ambiguous app state requires disclosure. This software is for an evaluation exercise. It cannot authorize construction, operation or professional certification.

## Official runs and evidence

Start with `python -m tools doctor` and `python -m tools pilot` for readiness diagnostics. A missing prerequisite or blocked release returns exit 2. No model call or dataset fetch is enabled by default. The official path needs a suitable Linux host with local Docker, the pinned Harbor CLI, approved dataset access and an authorized model and judge. Follow [local-model guidance](https://github.com/google-research/ple/blob/40357c967e22240509792623c54ffd4a61e044d3/docs/local-models.md) and the current host rules. Use separate clean development checkouts for each arm. Never copy baseline files into the candidate export.

Use `python -m tools COMMAND --help` to inspect options. Keep `--env-file`, trial designs, ledgers, traces and private logs outside Git. Only `pilot --run-local` attempts a launch, on the explicitly configured authenticated loopback route. Use `--check-first` to capture the actual staged report and its configuration receipt. An operator must inspect the stage outcomes. A zero process exit can include skipped work.

```bash
python -m tools ingest ../work/RUN --design ../work/RUN.design.json
python -m tools compare --control CONTROL_ID --candidate CANDIDATE_ID --output ../work/paired.json
python -m tools report --runs CANDIDATE_ID --output ../work/report-01
python -m tools figures --runs CANDIDATE_ID --output ../work/gallery-01
python -m tools release-check --runs CANDIDATE_ID --check ../work/CHECK/check.json
```

Substitute actual paths and run IDs only. With no official records, omit `--runs` for an explicit unattempted report and an empty compute panel. The analysis separates measured means from missing-as-zero coverage, collapses repeats by task and compares only matched designs. A complete release review requires real kit exports with original provenance and documented live stages. Rerun the unmodified kit's `validate` and `artifacts` commands from its own root against the final clean commit. Never treat this local checker as a host eligibility decision.

## Provenance

The candidate uses the official custom-openai starter and shared bridge. The pinned Hermes subprocess sample is a separate control. Its observed final-only usage event and shell-based file edits did not expose the per-call controls needed here. The base change is a confound for a direct starter comparison. See [NOTICE](NOTICE), [third-party dependencies](THIRD_PARTY.md) and [the Apache 2.0 license](LICENSE).
