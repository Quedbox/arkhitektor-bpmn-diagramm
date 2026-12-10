"""The model extracts this semantic tree; only the compiler creates graph IDs."""

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..contracts import Requirements
from .planning import ProcessPlan


class OutlineModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SemanticStage(OutlineModel):
    key: str = Field(min_length=1, max_length=120)
    name: str = Field(min_length=1, max_length=120)
    actor: str | None = Field(default=None, max_length=80)
    source_ids: list[str] = Field(min_length=1, max_length=12)
    source_action_ids: list[str] = Field(default_factory=list, max_length=16)
    task_kind: Literal["task", "userTask", "scriptTask"] = "task"


class OutlineBranch(OutlineModel):
    condition: str | None = Field(default=None, max_length=160)
    source_ids: list[str] = Field(default_factory=list, max_length=12)
    blocks: list["OutlineBlock"] = Field(max_length=80)


class OutlineBlock(OutlineModel):
    kind: Literal["action", "sequence", "decision", "parallel", "repeat", "outcome"]
    stage: str | None = None
    name: str | None = Field(default=None, max_length=120)
    source_ids: list[str] = Field(default_factory=list, max_length=12)
    blocks: list["OutlineBlock"] = Field(default_factory=list, max_length=80)
    branches: list[OutlineBranch] = Field(default_factory=list, max_length=8)
    target_stage: str | None = None
    repeat_when: str | None = Field(default=None, max_length=160)
    exit_when: str | None = Field(default=None, max_length=160)
    end_mode: Literal["normal", "terminate"] = "normal"

    @model_validator(mode="after")
    def meaningful_block(self):
        if self.kind == "action" and not self.stage:
            raise ValueError("Action block requires a semantic stage")
        if self.kind == "parallel" and len(self.branches) < 2:
            raise ValueError("Parallel block requires at least two branches")
        if self.kind == "parallel" and any(
            not branch.blocks for branch in self.branches
        ):
            raise ValueError("Parallel branches require explicit work")
        if self.kind == "decision" and not self.branches:
            raise ValueError("Decision requires a conditioned alternative")
        if self.kind == "decision" and any(
            not b.condition or not b.condition.strip() for b in self.branches
        ):
            raise ValueError("Every alternative requires its business condition")
        if self.kind == "repeat" and (not self.target_stage or not self.repeat_when):
            raise ValueError("Repeat requires existing target and condition")
        if self.kind == "sequence" and not self.blocks:
            raise ValueError("Sequence cannot be empty")
        if self.kind == "outcome" and not self.name:
            raise ValueError("Outcome requires a result label")
        if self.end_mode != "normal" and self.kind != "outcome":
            raise ValueError("Terminate is only an outcome mode")
        return self


class OutlineQuestion(OutlineModel):
    stage: str
    field: Literal["actor", "condition", "next_action", "outcome", "order"]
    question: str = Field(min_length=1, max_length=500)
    options: list[str] = Field(min_length=2, max_length=5)
    source_id: str
    impact: str = Field(min_length=1, max_length=300)


class OutlineTailUpdate(OutlineModel):
    after_stage: str
    blocks: list[OutlineBlock] = Field(min_length=1, max_length=80)


class OutlineFactsPatch(OutlineModel):
    upsert_stages: list[SemanticStage] = Field(default_factory=list, max_length=8)
    tail_updates: list[OutlineTailUpdate] = Field(default_factory=list, max_length=3)

    def apply(self, outline, answers):
        actor_stages = {a["stage"] for a in answers if a["field"] == "actor"}
        tail_stages = {a["stage"] for a in answers if a["field"] != "actor"}
        stages = {s.key: s for s in outline.stages}
        if len({s.key for s in self.upsert_stages}) != len(self.upsert_stages):
            raise ValueError("OUTLINE_FACT_SCOPE")
        for updated in self.upsert_stages:
            if updated.key in stages:
                before = stages[updated.key]
                if (
                    updated.key not in actor_stages
                    or updated.model_copy(update={"actor": before.actor}) != before
                ):
                    raise ValueError("OUTLINE_FACT_SCOPE")
                evidence = [
                    answer["source_id"]
                    for answer in answers
                    if answer["stage"] == updated.key
                    and answer["field"] == "actor"
                    and answer.get("source_id")
                ]
                updated = updated.model_copy(
                    update={
                        "source_ids": list(
                            dict.fromkeys([*before.source_ids, *evidence])
                        )
                    }
                )
            elif not tail_stages or not all(
                sid.startswith("answer_") for sid in updated.source_ids
            ):
                raise ValueError("OUTLINE_FACT_SOURCE")
            stages[updated.key] = updated
        replacements = {u.after_stage: u.blocks for u in self.tail_updates}
        if (
            len(replacements) != len(self.tail_updates)
            or set(replacements) - tail_stages
        ):
            raise ValueError("OUTLINE_FACT_SCOPE")
        changed = set()

        def edit(blocks):
            result = []
            for b in blocks:
                b = b.model_copy(deep=True)
                b.blocks = edit(b.blocks)
                for branch in b.branches:
                    branch.blocks = edit(branch.blocks)
                result.append(b)
                if b.kind == "action" and b.stage in replacements:
                    if b.stage in changed:
                        raise ValueError("OUTLINE_FACT_AMBIGUOUS_TARGET")
                    changed.add(b.stage)
                    result.extend(replacements[b.stage])
                    break
            return result

        blocks = edit(outline.blocks)
        if changed != set(replacements):
            raise ValueError("OUTLINE_FACT_UNKNOWN_TARGET")
        return ProcessOutline.model_validate(
            {
                **outline.model_dump(),
                "stages": [s.model_dump() for s in stages.values()],
                "blocks": [b.model_dump() for b in blocks],
                "questions": [],
            }
        )


class ProcessOutline(OutlineModel):
    process: bool
    reason: str | None = None
    title: str = Field(min_length=1, max_length=120)
    participants: list[str] = Field(default_factory=list, max_length=8)
    trigger: str = Field(min_length=1, max_length=120)
    trigger_source_ids: list[str] = Field(min_length=1, max_length=12)
    stages: list[SemanticStage] = Field(default_factory=list, max_length=80)
    blocks: list[OutlineBlock] = Field(default_factory=list, max_length=80)
    questions: list[OutlineQuestion] = Field(default_factory=list, max_length=3)

    @model_validator(mode="after")
    def unique_semantics(self):
        if len({s.key for s in self.stages}) != len(self.stages):
            raise ValueError("Duplicate semantic stage key")
        if len({p.casefold().strip() for p in self.participants}) != len(
            self.participants
        ):
            raise ValueError("Duplicate canonical participant")
        if self.process and (not self.stages or not self.blocks):
            raise ValueError("A process requires stages and semantic blocks")
        return self


OutlineBranch.model_rebuild()
OutlineBlock.model_rebuild()
ProcessOutline.model_rebuild()


class OutlineCompileError(ValueError):
    pass


@dataclass
class CompiledOutline:
    plan: ProcessPlan
    requirements: Requirements
    warnings: list[dict]
    stage_requirements: dict[str, list[str]]
    actors: dict[str, str]
