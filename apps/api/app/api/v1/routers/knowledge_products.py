from __future__ import annotations

import uuid
from typing import Annotated, Literal

import yaml
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response

from app.api.deps import (
    ApprovalRepositoryDep,
    get_compare_use_case,
    get_compile_use_case,
    get_context_package_use_case,
    get_create_use_case,
    get_decide_approval_use_case,
    get_get_use_case,
    get_list_use_case,
    get_submit_for_review_use_case,
    get_transition_use_case,
)
from app.api.v1.schemas import (
    ApprovalRequestResponse,
    CompileRequest,
    CreateKnowledgeProductRequest,
    DecideApprovalRequest,
    KnowledgeProductResponse,
    KnowledgeProductSummaryResponse,
    KnowledgeProductVersionResponse,
    TransitionRequest,
    UpdateKnowledgeProductRequest,
    VersionDiffResponse,
)
from app.application.context_package.use_cases import GetContextPackageUseCase
from app.application.governance.exceptions import ApprovalRequestNotFound, NoPendingApprovalRequest
from app.application.governance.use_cases import DecideApprovalUseCase, SubmitForReviewUseCase
from app.application.knowledge_product.dto import (
    CompileKnowledgeProductInput,
    CreateKnowledgeProductInput,
)
from app.application.knowledge_product.exceptions import (
    KnowledgeProductAlreadyExists,
    KnowledgeProductNotFound,
    KnowledgeProductVersionNotFound,
    KnowledgeProductVersionNotPublished,
)
from app.application.knowledge_product.use_cases import (
    CompareVersionsUseCase,
    CompileNewVersionUseCase,
    CreateKnowledgeProductUseCase,
    GetKnowledgeProductUseCase,
    ListKnowledgeProductsUseCase,
    TransitionStatusUseCase,
)
from app.api.deps import SessionDep
from app.core.security import CurrentUser, get_current_user, require_roles
from app.domain.governance.value_objects import Role
from app.domain.knowledge_product.value_objects import KnowledgeProductStatus
from app.infrastructure.db.models import KpCompileSession as CompileSession, KpCompileSessionEntry as CompileSessionEntry

router = APIRouter(prefix="/knowledge-products", tags=["knowledge-products"])

_OWNER_OR_ADMIN = require_roles(Role.KNOWLEDGE_OWNER, Role.ADMIN)
_REVIEWER_OR_ADMIN = require_roles(Role.REVIEWER, Role.ADMIN)


def _to_compile_input(compile_request: CompileRequest, source_extraction_run_id: uuid.UUID | None = None) -> CompileKnowledgeProductInput:
    from app.application.knowledge_product.dto import ProcessStepInput, RoleInput, ToolInput
    return CompileKnowledgeProductInput(
        process_overview={
            "summary": compile_request.process_overview.summary,
            "trigger": compile_request.process_overview.trigger,
            "outcome": compile_request.process_overview.outcome,
        },
        process_steps=[
            ProcessStepInput(
                name=s.name,
                description=s.description,
                responsible_role=s.responsible_role,
                inputs=s.inputs,
                outputs=s.outputs,
                decision=s.decision,
                tools_used=s.tools_used,
            )
            for s in compile_request.process_steps
        ],
        rules=[RuleInput(condition=r.condition, action=r.action, rationale=r.rationale) for r in compile_request.rules],
        policies=[RuleInput(condition=p.condition, action=p.action, rationale=p.rationale) for p in compile_request.policies],
        sla_target=compile_request.sla_target,
        escalations=[EscalationInput(after=e.after, escalate_to=e.escalate_to, action=e.action) for e in compile_request.escalations],
        roles=[RoleInput(name=r.name, responsibilities=r.responsibilities) for r in compile_request.roles],
        tools=[ToolInput(name=t.name, purpose=t.purpose) for t in compile_request.tools],
        created_by=compile_request.created_by,
        bump=compile_request.bump,
        source_extraction_run_id=source_extraction_run_id,
    )


@router.get("", response_model=list[KnowledgeProductSummaryResponse])
async def list_knowledge_products(
    use_case: Annotated[ListKnowledgeProductsUseCase, Depends(get_list_use_case)],
    _current_user: Annotated[CurrentUser, Depends(get_current_user)],
    status: str | None = Query(default=None),
    search: str | None = Query(default=None),
    limit: int = Query(default=50, le=200),
    offset: int = Query(default=0, ge=0),
) -> list[KnowledgeProductSummaryResponse]:
    products = await use_case.execute(status=status, search=search, limit=limit, offset=offset)
    return [KnowledgeProductSummaryResponse.from_domain(p) for p in products]


@router.post("", response_model=KnowledgeProductResponse, status_code=201)
async def create_knowledge_product(
    payload: CreateKnowledgeProductRequest,
    use_case: Annotated[CreateKnowledgeProductUseCase, Depends(get_create_use_case)],
    _current_user: Annotated[CurrentUser, Depends(_OWNER_OR_ADMIN)],
) -> KnowledgeProductResponse:
    try:
        product = await use_case.execute(
            CreateKnowledgeProductInput(
                product_key=payload.product_key,
                name=payload.name,
                owner=payload.owner,
                compile_input=_to_compile_input(payload.compile),
            )
        )
    except KnowledgeProductAlreadyExists as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return KnowledgeProductResponse.from_domain(product)


@router.get("/{product_id}/skill-bundles")
async def get_skill_bundles(
    product_id: uuid.UUID,
    use_case: Annotated[GetKnowledgeProductUseCase, Depends(get_get_use_case)],
    _current_user: Annotated[CurrentUser, Depends(get_current_user)],
    format: Literal["json", "markdown"] = Query(default="json"),
):
    try:
        product = await use_case.execute(product_id)
    except KnowledgeProductNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    v = product.current_version
    c = v.to_canonical_dict(product_key=product.product_key, name=product.name, owner=product.owner)
    meta = c.get("metadata", {})
    bundle = {
        "schema_version": "1.0",
        "source_product": {
            "id": meta.get("id", product.product_key),
            "name": meta.get("name", product.name),
            "version": meta.get("version", product.current_version.semver),
            "owner": meta.get("owner", product.owner),
        },
        "bundles": [
            {
                "id": f"SKILL-{product.product_key}-001",
                "agent_type": "general",
                "name": meta.get("name", product.name),
                "sla": (c.get("sla") or {}).get("target"),
                "process_overview": c.get("process_overview"),
                "capabilities": [
                    r.get("action") for r in (c.get("roles") or [])
                    if isinstance(r, dict) and r.get("responsibilities")
                ],
                "rules": [
                    {"condition": r.get("condition"), "action": r.get("action"), "rationale": r.get("rationale"), "sources": r.get("sources") or []}
                    for r in (c.get("rules") or [])
                    if isinstance(r, dict)
                ],
                "policies": [
                    {"condition": p.get("condition"), "action": p.get("action"), "rationale": p.get("rationale"), "sources": p.get("sources") or []}
                    for p in (c.get("policies") or [])
                    if isinstance(p, dict)
                ],
                "escalations": [
                    {"trigger": e.get("after") or e.get("trigger"), "escalate_to": e.get("escalate_to"), "action": e.get("action"), "sources": e.get("sources") or []}
                    for e in (c.get("escalations") or [])
                    if isinstance(e, dict)
                ],
                "process_steps": [
                    {
                        "name": s.get("name") if isinstance(s, dict) else s,
                        "description": s.get("description") if isinstance(s, dict) else None,
                        "responsible_role": s.get("responsible_role") if isinstance(s, dict) else None,
                        "tools_used": s.get("tools_used") if isinstance(s, dict) else [],
                        "inputs": s.get("inputs") if isinstance(s, dict) else [],
                        "outputs": s.get("outputs") if isinstance(s, dict) else [],
                        "decision": s.get("decision") if isinstance(s, dict) else None,
                        "sources": s.get("sources") if isinstance(s, dict) else [],
                    }
                    for s in ((c.get("process") or {}).get("steps") or [])
                ],
                "roles": [
                    {"name": r.get("name") if isinstance(r, dict) else r, "responsibilities": r.get("responsibilities") if isinstance(r, dict) else [], "sources": r.get("sources") if isinstance(r, dict) else []}
                    for r in (c.get("roles") or [])
                    if isinstance(r, dict) or isinstance(r, str)
                ],
                "tools": [
                    {"name": t.get("name") if isinstance(t, dict) else t, "purpose": t.get("purpose") if isinstance(t, dict) else None, "sources": t.get("sources") if isinstance(t, dict) else []}
                    for t in (c.get("tools") or [])
                    if isinstance(t, dict) or isinstance(t, str)
                ],
            }
        ],
    }

    if format == "markdown":
        b = bundle["bundles"][0]
        src = bundle["source_product"]
        lines = [
            "---",
            f'name: {b["id"]}',
            f'description: Skill bundle for {src["name"]} (v{src["version"]}) — generated from knowledge product {src["id"]}',
            "metadata:",
            f'  product_id: "{str(product_id)}"',
            f'  product_key: "{src["id"]}"',
            f'  version: "{src["version"]}"',
            f'  owner: "{src["owner"]}"',
            "---",
            "",
            f'# {src["name"]} — Agent Skill Bundle',
            "",
        ]
        if b.get("sla"):
            lines += [f'**SLA:** {b["sla"]}', ""]
        po = b.get("process_overview") or {}
        if po.get("summary"):
            lines += ["## Process Overview", "", po["summary"], ""]
        if po.get("trigger"):
            lines += [f'**Trigger:** {po["trigger"]}', ""]
        if po.get("outcome"):
            lines += [f'**Outcome:** {po["outcome"]}', ""]
        if b.get("rules"):
            lines += ["## Decision Rules", ""]
            for r in b["rules"]:
                lines.append(f'- **If** {r["condition"]} → {r["action"]}')
                if r.get("rationale"):
                    lines.append(f'  *(Rationale: {r["rationale"]})*')
            lines.append("")
        if b.get("policies"):
            lines += ["## Policies", ""]
            for p in b["policies"]:
                lines.append(f'- **{p["condition"]}** → {p["action"]}')
                if p.get("rationale"):
                    lines.append(f'  *(Rationale: {p["rationale"]})*')
            lines.append("")
        if b.get("escalations"):
            lines += ["## Escalation Paths", ""]
            for e in b["escalations"]:
                lines.append(f'- **Trigger:** {e["trigger"]} → **Escalate to:** {e["escalate_to"]} — {e["action"]}')
            lines.append("")
        if b.get("process_steps"):
            lines += ["## Process Steps", ""]
            for i, s in enumerate(b["process_steps"], 1):
                name = s.get("name") or f"Step {i}"
                lines.append(f'{i}. **{name}**')
                if s.get("description"):
                    lines.append(f'   {s["description"]}')
                if s.get("responsible_role"):
                    lines.append(f'   *Role: {s["responsible_role"]}*')
                if s.get("tools_used"):
                    lines.append(f'   *Tools: {", ".join(s["tools_used"])}*')
            lines.append("")
        if b.get("tools"):
            lines += ["## Tools & Systems", ""]
            for t in b["tools"]:
                purpose = f" — {t['purpose']}" if t.get("purpose") else ""
                lines.append(f'- `{t["name"]}`{purpose}')
            lines.append("")
        if b.get("roles"):
            lines += ["## Roles", ""]
            for r in b["roles"]:
                name = r.get("name") or r
                resps = r.get("responsibilities") or []
                lines.append(f'- **{name}**')
                for resp in resps:
                    lines.append(f'  - {resp}')
            lines.append("")

        filename = f'{src["id"].lower()}-skill-bundle.md'
        return Response(
            content="\n".join(lines),
            media_type="text/markdown",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    filename = f'{meta.get("id", product.product_key).lower()}-skill-bundle.json'
    import json
    return Response(
        content=json.dumps(bundle, indent=2),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/{product_id}", response_model=KnowledgeProductResponse)
async def get_knowledge_product(
    product_id: uuid.UUID,
    use_case: Annotated[GetKnowledgeProductUseCase, Depends(get_get_use_case)],
    _current_user: Annotated[CurrentUser, Depends(get_current_user)],
) -> KnowledgeProductResponse:
    try:
        product = await use_case.execute(product_id)
    except KnowledgeProductNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return KnowledgeProductResponse.from_domain(product)


@router.get("/{product_id}/context")
async def get_context_package(
    product_id: uuid.UUID,
    use_case: Annotated[GetContextPackageUseCase, Depends(get_context_package_use_case)],
    _current_user: Annotated[CurrentUser, Depends(get_current_user)],
    version_id: uuid.UUID | None = Query(default=None),
    format: Literal["json", "yaml"] = Query(default="json"),
):
    try:
        package = await use_case.execute(product_id, version_id)
    except KnowledgeProductNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except KnowledgeProductVersionNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except KnowledgeProductVersionNotPublished as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    if format == "yaml":
        return Response(content=yaml.dump(package, sort_keys=False), media_type="application/x-yaml")
    return package


@router.get("/{product_id}/versions", response_model=list[KnowledgeProductVersionResponse])
async def list_versions(
    product_id: uuid.UUID,
    use_case: Annotated[GetKnowledgeProductUseCase, Depends(get_get_use_case)],
    _current_user: Annotated[CurrentUser, Depends(get_current_user)],
) -> list[KnowledgeProductVersionResponse]:
    try:
        product = await use_case.execute(product_id)
    except KnowledgeProductNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return KnowledgeProductResponse.from_domain(product).versions


@router.get("/{product_id}/versions/{version_id}/compiled-pages")
async def get_compiled_pages(
    product_id: uuid.UUID,
    version_id: uuid.UUID,
    session: SessionDep,
    _current_user: Annotated[CurrentUser, Depends(get_current_user)],
) -> list[dict]:
    """Return compile sessions for a KP version, each with its page entries (compiled + discarded)."""
    from sqlalchemy import select as sa_select

    session_rows = (await session.execute(
        sa_select(CompileSession)
        .where(CompileSession.version_id == version_id)
        .order_by(CompileSession.created_at)
    )).scalars().all()

    result = []
    for s in session_rows:
        entry_rows = (await session.execute(
            sa_select(CompileSessionEntry)
            .where(CompileSessionEntry.session_id == s.id)
            .order_by(CompileSessionEntry.created_at)
        )).scalars().all()

        result.append({
            "session_id": str(s.id),
            "product_name": s.product_name,
            "brief_text": s.brief_text,
            "created_at": s.created_at.isoformat() if s.created_at else None,
            "pages": [
                {
                    "run_id": str(e.curation_entry_id) if e.curation_entry_id else None,
                    "page_id": str(e.page_id) if e.page_id else None,
                    "title": e.page_title,
                    "status": e.status,
                    "reason": e.reason,
                    "compiled_at": e.compiled_at.isoformat() if e.compiled_at else None,
                }
                for e in entry_rows
            ],
        })
    return result


async def _build_session_detail(session, s: CompileSession) -> dict:
    """Build a full compile session detail dict with page entries joined to web_page/web_source."""
    from sqlalchemy import select as sa_select
    from app.infrastructure.db.models import WebPage as WebPageModel, WebSource as WebSourceModel

    rows = (await session.execute(
        sa_select(CompileSessionEntry, WebPageModel.url, WebSourceModel.name.label("source_name"))
        .outerjoin(WebPageModel, WebPageModel.id == CompileSessionEntry.page_id)
        .outerjoin(WebSourceModel, WebSourceModel.id == WebPageModel.source_id)
        .where(CompileSessionEntry.session_id == s.id)
        .order_by(CompileSessionEntry.compiled_at.desc().nulls_last(), CompileSessionEntry.created_at)
    )).all()

    pages = [
        {
            "page_id": str(e.page_id) if e.page_id else None,
            "title": e.page_title,
            "url": url,
            "source_name": source_name,
            "status": e.status,
            "reason": e.reason,
            "compiled_at": e.compiled_at.isoformat() if e.compiled_at else None,
        }
        for e, url, source_name in rows
    ]
    totals = {
        "compiled": sum(1 for p in pages if p["status"] == "compiled"),
        "not_relevant": sum(1 for p in pages if p["status"] == "not_relevant"),
        "discarded": sum(1 for p in pages if p["status"] == "discarded"),
        "failed": sum(1 for p in pages if p["status"] == "failed"),
    }
    return {
        "session_id": str(s.id),
        "status": s.status,
        "created_at": s.created_at.isoformat() if s.created_at else None,
        "completed_at": s.completed_at.isoformat() if s.completed_at else None,
        "brief_text": s.brief_text,
        "totals": totals,
        "pages": pages,
    }


@router.get("/{product_id}/latest-compile-session")
async def get_latest_compile_session(
    product_id: uuid.UUID,
    session: SessionDep,
    _current_user: Annotated[CurrentUser, Depends(get_current_user)],
) -> dict | None:
    """Return the most recent compile session for a product, with all entries, totals, and brief."""
    from sqlalchemy import select as sa_select

    s = (await session.execute(
        sa_select(CompileSession)
        .where(CompileSession.knowledge_product_id == product_id)
        .order_by(CompileSession.created_at.desc())
        .limit(1)
    )).scalar_one_or_none()

    if not s:
        return None

    return await _build_session_detail(session, s)


@router.put("/{product_id}", response_model=KnowledgeProductResponse)
async def update_knowledge_product(
    product_id: uuid.UUID,
    payload: UpdateKnowledgeProductRequest,
    compile_use_case: Annotated[CompileNewVersionUseCase, Depends(get_compile_use_case)],
    get_use_case: Annotated[GetKnowledgeProductUseCase, Depends(get_get_use_case)],
    _current_user: Annotated[CurrentUser, Depends(_OWNER_OR_ADMIN)],
) -> KnowledgeProductResponse:
    try:
        await compile_use_case.execute(product_id, _to_compile_input(payload.compile))
        product = await get_use_case.execute(product_id)
    except KnowledgeProductNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return KnowledgeProductResponse.from_domain(product)


@router.post("/{product_id}/versions/{version_id}/submit-for-review", response_model=KnowledgeProductResponse)
async def submit_for_review(
    product_id: uuid.UUID,
    version_id: uuid.UUID,
    payload: TransitionRequest,
    use_case: Annotated[SubmitForReviewUseCase, Depends(get_submit_for_review_use_case)],
    _current_user: Annotated[CurrentUser, Depends(_OWNER_OR_ADMIN)],
) -> KnowledgeProductResponse:
    try:
        product, _request = await use_case.execute(product_id, version_id, payload.actor_id)
    except KnowledgeProductNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:  # domain.DomainError on illegal transition
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return KnowledgeProductResponse.from_domain(product)


@router.get("/{product_id}/versions/{version_id}/pending-approval", response_model=ApprovalRequestResponse | None)
async def get_pending_approval(
    product_id: uuid.UUID,  # noqa: ARG001 - kept for URL symmetry / future ownership checks
    version_id: uuid.UUID,
    approval_repository: ApprovalRepositoryDep,
    _current_user: Annotated[CurrentUser, Depends(get_current_user)],
) -> ApprovalRequestResponse | None:
    request = await approval_repository.get_pending_for_version(version_id)
    return ApprovalRequestResponse.from_domain(request) if request else None


@router.post("/{product_id}/approval-requests/{request_id}/decide", response_model=ApprovalRequestResponse)
async def decide_approval(
    product_id: uuid.UUID,
    request_id: uuid.UUID,
    payload: DecideApprovalRequest,
    use_case: Annotated[DecideApprovalUseCase, Depends(get_decide_approval_use_case)],
    current_user: Annotated[CurrentUser, Depends(_REVIEWER_OR_ADMIN)],
) -> ApprovalRequestResponse:
    try:
        _product, request = await use_case.execute(
            product_id, request_id, current_user.user_id, payload.decision, payload.comment
        )
    except ApprovalRequestNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (NoPendingApprovalRequest, KnowledgeProductNotFound) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return ApprovalRequestResponse.from_domain(request)


@router.post("/{product_id}/versions/{version_id}/publish", response_model=KnowledgeProductResponse)
async def publish(
    product_id: uuid.UUID,
    version_id: uuid.UUID,
    payload: TransitionRequest,
    use_case: Annotated[TransitionStatusUseCase, Depends(get_transition_use_case)],
    _current_user: Annotated[CurrentUser, Depends(_OWNER_OR_ADMIN)],
) -> KnowledgeProductResponse:
    return await _transition(use_case, product_id, version_id, KnowledgeProductStatus.PUBLISHED, payload.actor_id)


@router.post("/{product_id}/versions/{version_id}/retire", response_model=KnowledgeProductResponse)
async def retire(
    product_id: uuid.UUID,
    version_id: uuid.UUID,
    payload: TransitionRequest,
    use_case: Annotated[TransitionStatusUseCase, Depends(get_transition_use_case)],
    _current_user: Annotated[CurrentUser, Depends(_OWNER_OR_ADMIN)],
) -> KnowledgeProductResponse:
    return await _transition(use_case, product_id, version_id, KnowledgeProductStatus.RETIRED, payload.actor_id)


async def _transition(
    use_case: TransitionStatusUseCase,
    product_id: uuid.UUID,
    version_id: uuid.UUID,
    target: KnowledgeProductStatus,
    actor_id: uuid.UUID,
) -> KnowledgeProductResponse:
    try:
        product = await use_case.execute(product_id, version_id, target, actor_id)
    except KnowledgeProductNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:  # domain.DomainError on illegal transition
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return KnowledgeProductResponse.from_domain(product)


@router.get("/{product_id}/versions/{from_version_id}/diff/{to_version_id}", response_model=VersionDiffResponse)
async def compare_versions(
    product_id: uuid.UUID,
    from_version_id: uuid.UUID,
    to_version_id: uuid.UUID,
    use_case: Annotated[CompareVersionsUseCase, Depends(get_compare_use_case)],
    _current_user: Annotated[CurrentUser, Depends(get_current_user)],
) -> VersionDiffResponse:
    try:
        diff = await use_case.execute(product_id, from_version_id, to_version_id)
    except KnowledgeProductNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return VersionDiffResponse(diff=diff)
