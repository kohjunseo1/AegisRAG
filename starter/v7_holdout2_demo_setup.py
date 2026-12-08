"""Initialize only the synthetic Holdout2 final login; no data or ACL bypass.
Reuse existing administrator credential hash, do not print credentials."""
from . import config
from .v7_acl_runtime import target_guard
from .v7_rebuild_store import connect,guard
from .v7_ranking import require,emit

def main():
    require(config.V7_HOLDOUT2_FINAL and config.DB_PORT==5548,"H2_DEMO_TARGET")
    env=target_guard()
    from .v7_rebuild_review_ui import import_admins
    from .business_admin import prepare,connection
    with connect(env) as c,c.cursor() as cur:
        guard(cur)
        cur.execute("SELECT privacy_status,count(*) FROM rag.document_info GROUP BY privacy_status")
        states=dict(cur.fetchall())
        require(sum(states.values())==756 and states.get("READY",0)>0,"H2_DEMO_DATA")
        cur.execute("SELECT count(*) FROM auth.user_info WHERE login_id='businessadmin'")
        exists=cur.fetchone()[0]
    if not exists:import_admins(env)
    prepare()
    with connection() as c:
        require(c.execute("SELECT current_database() AS db").fetchone()["db"]==config.DB_NAME,"H2_DEMO_AUTH_TARGET")
    emit("H2_DEMO_AUTH_READY",db=config.DB_NAME,states=states,existing_login=True)
if __name__=="__main__":main()
