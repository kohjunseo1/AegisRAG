"""Explicit local synthetic policy preset via the existing audited API.
No DB/model ingestion, no credential storage. Dry-run unless --apply.
"""
import argparse
import getpass
from . import config
from .v7_acl_runtime import target_guard
from .v7_rebuild_service_check import BASE, checked, login
from .v7_ranking import require,emit

KINDS=("person","phone","email","address","rrn","account","card")
POSITIONS=("팀장","과장","사원")


def preset(position):
    require(position in POSITIONS,"DEMO_POLICY_POSITION")
    return dict(search_scope="OWN" if position=="사원" else "TEAM",
                restore={k:"PARTIAL" if k in ("rrn","account","card")
                         else "FULL" if position=="팀장" or
                         (position=="과장" and k in ("person","phone")) else "PARTIAL"
                         for k in KINDS})


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--apply",action="store_true")
    a=p.parse_args()
    target_guard()
    require(config.V7_HOLDOUT2_FINAL and config.V7_REBUILD_E2E,"DEMO_POLICY_TARGET")
    s,me=login("businessadmin",getpass.getpass("businessadmin password: "))
    require(me.get("synthetic_admin_preview") and me.get("can_manage_users")
            and me["role_code"]=="ADMIN","DEMO_POLICY_ADMIN")
    data=checked(s.get(BASE+"/api/admin/data",timeout=30))
    for team in data["teams"]:
        if not team["is_active"]:continue
        tid=team["team_id"]
        old={r["position_code"]:r for r in data["policies"] if r["team_id"]==tid}
        rows=[]
        for position in POSITIONS:
            row=old.get(position)
            desired=preset(position)
            # Preserve any broader explicitly configured ALL policy; this local
            # DB migration does not support ALL for staff.
            if row and row["search_scope"]=="ALL":continue
            if row and row["search_scope"]==desired["search_scope"] and row["can_restore"] and all(row["restore_"+k]==v for k,v in desired["restore"].items()):continue
            rows.append(dict(position_code=position,version=row["updated_at"] if row else None,**desired))
        emit("V7_DEMO_POLICY_PLAN",team_id=tid,positions=[r["position_code"] for r in rows],apply=a.apply)
        if rows and a.apply:
            result=checked(s.post(BASE+"/api/admin/policies/batch",json=dict(team_id=tid,policies=rows,reason="합성 실험 직책별 기본 권한 적용"),timeout=30))
            emit("V7_DEMO_POLICY_SAVED",team_id=tid,saved=result["saved"])
    checked(s.post(BASE+"/api/logout",json={},timeout=20))
    emit("V7_DEMO_POLICY_COMPLETE",applied=a.apply)


if __name__=="__main__":main()
