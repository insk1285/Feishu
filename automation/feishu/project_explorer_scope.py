"""Offline Project Explorer permission/projection contract.

No network, credential, UI server or live ACL implementation. The caller
must authenticate the requester and independently read/authorize the exact
source record and its reference fields before constructing an AccessGrant.
An all-owner index, row ordinal, guessed owner or user-supplied grant is
NOT an authorization source. No stable links are emitted by this module.
"""
from dataclasses import dataclass
import hashlib
import json

from unified_reference_search import ReferenceIndex, SearchError, queries, LIMIT


@dataclass(frozen=True)
class AccessGrant:
    # Trusted adapter evidence bound to requester, exact observed row and
    # explicitly visible reference fields. Never deserialize from UI input.
    principal: str
    row_digest: str
    visible_refs: frozenset
    allow_direct_edges: bool = False


def row_digest(row):
    """Ephemeral observation binding, NOT a stable record ID or ACL proof."""
    body = {"source":row["source"],"source_row_ordinal":row["source_row_ordinal"],
            "refs":sorted(row["refs"]),"edges":sorted(row["edges"]),
            "field_format_review":sorted(row["field_format_review"]),
            "stable_key":row["stable_key"]}
    return hashlib.sha256(json.dumps(body,sort_keys=True,separators=(",",":"),
                                     ensure_ascii=False).encode("utf-8")).hexdigest()


def scoped_search(index,kind,raw,*,principal,authorize,offset=0,limit=100):
    """Pure projection; authorization precedes every count and pagination.

    authorize(principal, row) is an injected TRUSTED adapter, not a caller
    assertion. Return None for a denied row; return AccessGrant only after
    validating live source identity, row access and permitted fields.
    An exception, malformed or stale grant stops the entire query without
    producing any partial/hidden-row counts. No cross-record traversal.
    """
    if not isinstance(index,ReferenceIndex) or not isinstance(principal,str) or not principal.strip():
        raise SearchError("EXPLORER_AUTHENTICATED_CONTEXT_REQUIRED")
    if not callable(authorize):
        raise SearchError("EXPLORER_AUTHORIZATION_PROVIDER_REQUIRED")
    if type(offset)!=int or type(limit)!=int or offset<0 or not 1<=limit<=LIMIT:
        raise SearchError("SEARCH_PAGE_BOUND")
    wanted=queries(kind,raw)
    hits=sorted({i for ref in wanted for i in index.by_token.get(ref,[])})
    scoped=ReferenceIndex()
    for pos in hits:
        row=index.rows[pos]
        # Do not let the adapter mutate the in-memory authoritative index.
        snapshot={**row,"refs":frozenset(row["refs"]),"edges":frozenset(row["edges"]),
                  "field_format_review":frozenset(row["field_format_review"])}
        digest=row_digest(snapshot)
        try:
            grant=authorize(principal,snapshot)
        except Exception:
            raise SearchError("EXPLORER_AUTHORIZATION_UNAVAILABLE") from None
        if grant is None:
            continue
        if (not isinstance(grant,AccessGrant) or grant.principal!=principal
                or grant.row_digest!=digest or type(grant.visible_refs) is not frozenset
                or not grant.visible_refs<=row["refs"] or type(grant.allow_direct_edges) is not bool):
            raise SearchError("EXPLORER_GRANT_SCOPE_OR_SNAPSHOT_MISMATCH")
        visible=grant.visible_refs
        if not visible & wanted:
            continue
        permitted_edges={edge for edge in row["edges"] if grant.allow_direct_edges
                         and edge[0] in visible and edge[1] in visible}
        # Use only approved typed observations. Unapproved format-review
        # column names and hidden references are not shown or counted.
        clean={"source":row["source"],"source_row_ordinal":len(scoped.rows)+1,
               "refs":set(visible),"edges":permitted_edges,
               "field_format_review":set(),"stable_key":None}
        ix=len(scoped.rows)
        scoped.rows.append(clean)
        for ref in visible:
            scoped.by_token[ref].append(ix)
    result=scoped.search(kind,raw,offset,limit)
    # An ordinal is not a source locator. Avoid exposing even a filtered
    # synthetic ordinal or attaching an unverified URL/record link.
    for record in result["records"]:
        record.pop("source_row_ordinal",None)
        record.pop("stable_mail_key",None)
        record.pop("field_format_review",None)
        record["source_locator_state"]="NOT_VERIFIED"
    result.pop("row_ordinal",None)
    result.update({"scope":"AUTHORIZED_REFERENCE_PROJECTION_ONLY",
                   "permission_provider":"INJECTED_NOT_TENANT_ATTESTED",
                   "stable_links_enabled":False,"shared_ui_enabled":False,
                   "hidden_row_counts_disclosed":False,
                   "source_freshness":"NOT_ATTESTED"})
    return result
