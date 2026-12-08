"""팀·직책 정책의 검색 범위에 ALL(모든 팀의 확정 문서) 추가.

- 관리팀처럼 회사 전체 문서를 봐야 하는 팀에 쓰기 위한 값입니다.
- 확정(CONFIRMED) 문서만 대상입니다. 미확정 문서는 ALL 이어도 검색되지 않습니다.
- 복원 규칙은 그대로입니다. ALL 은 검색 범위만 넓히고, 개인정보 복원 수준은 7종 설정을 따릅니다.
- 역할 표(auth.role_info)의 search_scope 는 권한 계산에 쓰지 않으므로 바꾸지 않습니다.
"""
from alembic import op

revision = '0008'
down_revision = '0007'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('ALTER TABLE auth.team_position_policy DROP CONSTRAINT team_position_policy_search_scope_check')
    op.execute("""ALTER TABLE auth.team_position_policy ADD CONSTRAINT team_position_policy_search_scope_check
        CHECK (search_scope IN ('OWN','TEAM','NONE','ALL'))""")


def downgrade():
    # ALL 정책이 남아 있으면 제약을 되돌릴 수 없으므로, 먼저 검색 불가로 바꾼 뒤 되돌립니다.
    op.execute("""UPDATE auth.team_position_policy SET search_scope='NONE', can_restore=false,
        restore_person='NONE',restore_phone='NONE',restore_email='NONE',restore_address='NONE',
        restore_rrn='NONE',restore_account='NONE',restore_card='NONE' WHERE search_scope='ALL'""")
    op.execute('ALTER TABLE auth.team_position_policy DROP CONSTRAINT team_position_policy_search_scope_check')
    op.execute("""ALTER TABLE auth.team_position_policy ADD CONSTRAINT team_position_policy_search_scope_check
        CHECK (search_scope IN ('OWN','TEAM','NONE'))""")
