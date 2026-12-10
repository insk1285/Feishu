"""Synthetic-only Project Explorer access projection tests."""
import json
import unittest
from dataclasses import replace
from project_explorer_scope import AccessGrant,row_digest,scoped_search
from unified_reference_search import ReferenceIndex,SearchError

P=("AMEA","AMEA2026000001")
Q=("AMEA","AMEA2026000002")
H=("H","H209SC26000001")
S=("SAM","SAM20260000001")

class ExplorerScopeTests(unittest.TestCase):
    def setUp(self):
        self.idx=ReferenceIndex()
        self.idx.add("Allowed project",1,{"a":{P},"h":{H},"s":{S}},(("a","h"),("a","s")))
        self.idx.add("Restricted project",1,{"a":{P},"q":{Q}},())
        self.idx.add("Allowed project",2,{"a":{P},"h":{H}},(("a","h"),))
        self.principal="synthetic-user"

    def grant(self,user,row,refs=None,edges=True):
        return AccessGrant(user,row_digest(row),frozenset(row["refs"] if refs is None else refs),edges)

    def search(self,authorize,**kw):
        return scoped_search(self.idx,"AMEA",P[1],principal=self.principal,authorize=authorize,**kw)

    def test_deny_before_counts_and_pagination(self):
        def allowed(user,row):
            if row["source"]=="Allowed project":
                return self.grant(user,row)
        out=self.search(allowed,offset=1,limit=1)
        self.assertEqual(out["matched_source_rows"],2)
        self.assertEqual(out["source_row_counts"],{"Allowed project":2})
        self.assertEqual(out["records_remaining"],0)
        self.assertEqual(len(out["records"]),1)
        self.assertNotIn("Restricted project",json.dumps(out))
        self.assertNotIn(Q[1],json.dumps(out))
        self.assertFalse(out["shared_ui_enabled"])
        self.assertFalse(out["stable_links_enabled"])
        self.assertNotIn("source_row_ordinal",out["records"][0])
        self.assertEqual(out["records"][0]["source_locator_state"],"NOT_VERIFIED")

    def test_hidden_query_reference_does_not_match(self):
        out=self.search(lambda user,row:self.grant(user,row,row["refs"]-{P}))
        self.assertEqual(out["matched_source_rows"],0)
        self.assertEqual(out["source_row_counts"],{})
        self.assertEqual(out["direct_reference_edges_total"],0)

    def test_hidden_field_and_edge_not_disclosed(self):
        def allowed(user,row):
            if row["source"]=="Allowed project":
                return self.grant(user,row,{P,H})
        out=self.search(allowed)
        self.assertEqual(out["direct_reference_edges_total"],1)
        self.assertNotIn(S[1],json.dumps(out))
        out=self.search(lambda user,row:self.grant(user,row,{P},False))
        self.assertEqual(out["direct_reference_edges_total"],0)
        self.assertNotIn(H[1],json.dumps(out))

    def test_cross_user_stale_or_invented_grant_fails_closed(self):
        for mutate in (lambda g:replace(g,principal="different"),
                       lambda g:replace(g,row_digest="0"*64),
                       lambda g:replace(g,visible_refs=g.visible_refs|{("H","invented")}),
                       lambda g:replace(g,allow_direct_edges=1)):
            with self.assertRaisesRegex(SearchError,"EXPLORER_GRANT_SCOPE_OR_SNAPSHOT_MISMATCH"):
                self.search(lambda u,r:mutate(self.grant(u,r)))

    def test_missing_provider_or_provider_error_no_partial_response(self):
        with self.assertRaisesRegex(SearchError,"EXPLORER_AUTHORIZATION_PROVIDER_REQUIRED"):
            self.search(None)
        def partial(user,row):
            if row["source"]=="Restricted project":
                raise RuntimeError("private error")
            return self.grant(user,row)
        with self.assertRaisesRegex(SearchError,"^EXPLORER_AUTHORIZATION_UNAVAILABLE$"):
            self.search(partial)
        self.assertEqual(self.search(lambda u,r:None)["matched_source_rows"],0)

    def test_original_index_not_mutated(self):
        original=self.idx.search("AMEA",P[1])
        def adapter(user,row):
            grant=self.grant(user,row)
            row["refs"]=frozenset()
            return grant
        self.search(adapter)
        self.assertEqual(self.idx.search("AMEA",P[1]),original)


if __name__=="__main__":
    unittest.main()
