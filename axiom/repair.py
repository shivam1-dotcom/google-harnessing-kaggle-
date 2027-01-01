"""Optimistic file transactions with staged validation and rollback."""

from __future__ import annotations

import asyncio
import copy
import json
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field

from .checks import Check, State
from .checks.relations import PhysicalRelation
from .control import Budget, Exhausted
from .io import MAX_PROJECT, TaskIO, batches, sha


def prefer(before: list[Check], after: list[Check], *, improved: bool = False) -> bool:
    """Do not silently drop constraints, even if a new objective looks better."""
    previous = {c.key: c for c in before}
    current = {c.key: c for c in after}
    if (
        len(current) != len(after)
        or len(previous) != len(before)
        or not previous.keys() <= current.keys()
    ):
        return False
    for k, a in current.items():
        b = previous.get(k)
        if a.hard and a.state == State.FAIL and (b is None or b.state != State.FAIL):
            return False
        if b and b.hard and (not a.hard or (b.state == State.PASS and a.state != State.PASS)):
            return False
        if b and b.state == State.FAIL and a.state in {State.NA, State.UNKNOWN}:
            return False
        if b is None and a.state == State.UNKNOWN:
            return False
    if any(
        b.state != State.PASS and current[k].state == State.PASS and b.hard for k, b in previous.items()
    ):
        return True
    return improved and all(c.state in {State.PASS, State.NA} for c in before + after if c.hard)


class Regression(RuntimeError):
    pass


def merge_versions(*snapshots: dict[str, str] | None) -> dict[str, str]:
    """A single promotion cannot rely on two versions of the same input."""
    versions = {}
    for group in snapshots:
        if group is None:
            continue
        for path, digest in group.items():
            if not digest or versions.setdefault(path, digest) != digest:
                raise Regression("inconsistent source versions before promotion")
    return versions


class RejectedMethod(ValueError):
    """An independent physical law rejected one calculation before any promotion."""

    def __init__(self, check: Check):
        super().__init__(check.reason)
        self.check = check


@dataclass(frozen=True)
class Amendment:
    """One proposed expression may change. Never mutate an accepted project."""

    proposal: dict
    index: int
    check: Check

    @classmethod
    def bind(cls, args: dict, rejection: RejectedMethod):
        failed = rejection.check
        if failed.state != State.FAIL or not failed.outputs or not failed.key.startswith("physical/"):
            return None
        if len(json.dumps(args, ensure_ascii=False).encode()) > 120000:
            return None
        index = [i for i, c in enumerate(args["calculations"]) if "physical/" + c["key"] == failed.key]
        if len(index) != 1:
            return None
        return cls(copy.deepcopy(args), index[0], failed)

    @property
    def target(self):
        return self.proposal["calculations"][self.index]["key"]

    def suggestion(self, relations: tuple[PhysicalRelation, ...]) -> str | None:
        """Mention a correction only when its exact input roles are traceable.

        This is advice about an uncommitted method. The worker still decides
        whether the premises hold. Every selection gets a fresh full plan,
        independent source audit and output read-back.
        """
        matches = [r for r in relations if r.target == self.target]
        if len(matches) != 1 or self.proposal["calculations"][self.index].get("assumptions"):
            return None
        relation = matches[0]
        expected = tuple(k for _, k in relation.factors)
        if (
            relation.assumption
            or set(expected) != set(self.check.evidence)
            or len(set(expected)) != len(expected)
        ):
            return None
        records = self.proposal["inputs"]
        for role, key in relation.factors:
            # A model-created alias, an inferred value and a bare number are
            # insufficient. Require the primary locator to name that field.
            found = [v for v in records if v["key"] == key]
            if len(found) != 1 or role != key or not key.isascii() or not key.isidentifier():
                return None
            locators = found[0].get("sources")
            if not isinstance(locators, list) or not locators:
                return None
            if any(
                not isinstance(s, dict) or s.get("field") != key or not s.get("path") for s in locators
            ):
                return None
        expression = relation.candidate()
        if not expression or expression == self.proposal["calculations"][self.index]["expression"]:
            return None
        return expression

    def amend(self, expression):
        current = self.proposal["calculations"][self.index]["expression"]
        if not isinstance(expression, str) or not expression.strip() or len(expression) > 512:
            raise ValueError("supply a short replacement expression")
        if expression.strip() == current.strip():
            raise ValueError("the rejected expression is unchanged")
        args = copy.deepcopy(self.proposal)
        args["calculations"][self.index]["expression"] = expression
        return args


@dataclass(frozen=True)
class FormulaChoice:
    """A single, uncommitted repair. Keep a detached snapshot for revalidation."""

    target: str
    expression: str
    arguments: str
    manual: Amendment | None = None
    condition: str = ""

    def restore(self):
        return json.loads(self.arguments)


@dataclass
class Transaction:
    io: TaskIO
    budget: Budget
    journal: list[dict] = field(default_factory=list)
    rollbacks: int = 0

    async def replace(
        self,
        proposed: dict[str, bytes],
        previous: dict[str, bytes | None],
        validate: Callable[[dict[str, bytes]], bool],
        *,
        explicit_update: bool = False,
        counts_as_delivery: bool = True,
        dependencies: dict[str, str] | None = None,
    ) -> dict[str, bytes]:
        # Compare the same observed evidence again in the task environment,
        # across the whole promotion, without sending each file over the wire.
        # A validator sees a separate view. Keep the original byte snapshots
        # across awaits, including when no output needs replacing.
        proposed, previous = dict(proposed), dict(previous)
        dependencies = dict(dependencies or {})
        if any(not isinstance(v, bytes) for v in proposed.values()) or any(
            v is not None and not isinstance(v, bytes) for v in previous.values()
        ):
            raise ValueError("immutable file bytes required")

        def accepted(data):
            view = dict(data)
            return validate(view) and view == data

        if dependencies.keys() & proposed.keys() or any(
            path != self.io.path(path) or not version for path, version in dependencies.items()
        ):
            raise ValueError("invalid promotion dependencies")
        if set(proposed) != set(previous) or not proposed or len(proposed) > 40:
            raise ValueError("incomplete snapshot")
        if self.io.recovery_required.intersection(proposed):
            raise Regression("preserve files awaiting recovery review")
        if (
            sum(len(v) for v in proposed.values()) + sum(len(v or b"") for v in previous.values())
            > MAX_PROJECT
        ):
            raise ValueError("transaction memory limit")
        if not accepted(proposed):
            raise Regression("candidate rejected before staging")
        changed = [k for k in sorted(proposed) if proposed[k] != previous[k]]
        if not changed:

            async def confirm_input(path):
                if sha(await self.io.read(path, missing=True)) != dependencies[path]:
                    raise Regression("stale snapshot of a dependency")

            async def confirm_output(path):
                if await self.io.read(path, missing=True) != proposed[path]:
                    raise Regression("stale snapshot on unchanged output")

            # Discard the read bytes after each comparison. Keep evidence
            # and deliverables in separate windows of at most four reads.
            await batches(dependencies, confirm_input)
            await batches(proposed, confirm_output)
            if not accepted(proposed):
                raise Regression("unchanged output no longer verified")
            return proposed
        # An unchanged member is still part of the verified candidate. Test
        # it in the same helper as each external input before replacing any
        # other member. It is never a rollback destination.
        dependencies.update({k: sha(proposed[k]) for k in proposed.keys() - set(changed)})
        if self.budget.left < min(2, self.budget.seconds * 0.1):
            raise Exhausted("insufficient commit margin")
        prefix = self.io.scratch + "/" + secrets.token_hex(8)
        order = {path: n for n, path in enumerate(changed)}

        async def prepare(path):
            n = order[path]
            if (
                self.io.contracts.permit(path, scratch=self.io.scratch, explicit_update=explicit_update)
                != path
            ):
                raise ValueError("noncanonical destination")
            old = previous[path]
            if await self.io.read(path, missing=True) != old:
                raise Regression("stale snapshot or conflicting writer")
            newpath = f"{prefix}.{n}.next"
            oldpath = f"{prefix}.{n}.prev" if old is not None else None
            data = await self.io.stage(newpath, proposed[path])
            # The helper copies and checks every backup locally, against
            # these snapshot digests, before touching the first destination.
            return data, dict(
                path=path, new=newpath, old=oldpath, before=sha(old), after=sha(proposed[path])
            )

        prepared = await batches(changed, prepare)
        staged = {k: pair[0] for k, pair in prepared.items()}
        records = [pair[1] for pair in prepared.values()]
        if not accepted({**proposed, **staged}):
            raise Regression("candidate rejected after staging")
        payload = {
            "root": self.io.scratch,
            "files": records,
            "restore": False,
            "dependencies": dependencies,
        }
        await self.io.stage(prefix + ".journal", json.dumps(payload, sort_keys=True).encode())
        entry = {"files": records, "status": "staged"}
        self.journal.append(entry)
        if self.budget.left < min(2.0, self.budget.seconds * 0.1):
            raise Exhausted("insufficient promotion margin")
        try:
            await self.io.action(payload)
            actual = await self.io.read_set(proposed)
            if actual != proposed or not accepted(actual):
                raise Regression("final verification failed")
        except (Exception, asyncio.CancelledError) as original:
            entry["status"] = "recovery required"
            # Keep this group unconfirmed if recovery itself is interrupted.
            self.io.recovery_required.update(changed)
            if not self.io.session.cancelled.is_set():
                try:
                    # Acknowledgment covers the original promotion only.
                    # Restore each member only if it still contains our bytes.
                    await self.io.action({**payload, "restore": True})
                    for path in changed:
                        if await self.io.read(path, missing=True) != previous[path]:
                            raise Regression("restoration incomplete")
                    entry["status"] = "restored"
                    self.io.recovery_required.difference_update(changed)
                    self.rollbacks += 1
                except Exception as recovery:
                    if isinstance(original, asyncio.CancelledError):
                        raise original from recovery
                    raise Regression("unconfirmed restoration. Reopen destinations") from recovery
            raise original
        entry["status"] = "committed"
        self.io.written.update({p: sha(data) for p, data in actual.items()})
        if counts_as_delivery and self.budget.first_valid is None:
            self.budget.first_valid = self.budget.elapsed
        return actual
