-- 标讯雷达 R1 目标结构。仅在空白、独立的团队库运行，禁止向旧库直接套用。
PRAGMA foreign_keys=ON;
BEGIN IMMEDIATE;
CREATE TABLE workspace(
 id TEXT PRIMARY KEY NOT NULL, singleton INTEGER NOT NULL UNIQUE CHECK(singleton=1),
 name TEXT NOT NULL, tz TEXT NOT NULL DEFAULT 'Asia/Shanghai', plan TEXT NOT NULL CHECK(plan IN('trial','paid','readonly','closed')),
 seats INTEGER NOT NULL CHECK(seats>0), expires_at TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE dept(id TEXT PRIMARY KEY NOT NULL,name TEXT NOT NULL UNIQUE);
CREATE TABLE member(
 id TEXT PRIMARY KEY NOT NULL, login TEXT NOT NULL UNIQUE, display TEXT NOT NULL, dept_id TEXT NOT NULL REFERENCES dept,
 role TEXT NOT NULL CHECK(role IN('admin','manager','member')), active INTEGER NOT NULL DEFAULT 1 CHECK(active IN(0,1)),
 pass_hash TEXT, auth_epoch INTEGER NOT NULL DEFAULT 1, policy_version INTEGER NOT NULL DEFAULT 1, version INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL
);
CREATE TABLE session_token(
 digest TEXT PRIMARY KEY NOT NULL, member_id TEXT NOT NULL REFERENCES member, purpose TEXT NOT NULL CHECK(purpose IN('session','invite','reset')),
 auth_epoch INTEGER NOT NULL, csrf_digest TEXT, last_at TEXT NOT NULL, expires_at TEXT NOT NULL, revoked_at TEXT
);
CREATE TABLE preference(
 dept_id TEXT PRIMARY KEY NOT NULL REFERENCES dept, keywords TEXT NOT NULL DEFAULT '[]', extended TEXT NOT NULL DEFAULT '[]', excluded TEXT NOT NULL DEFAULT '[]',
 sources TEXT NOT NULL DEFAULT '[]', match_mode TEXT NOT NULL DEFAULT 'any' CHECK(match_mode IN('any','all')),
 run_time TEXT NOT NULL DEFAULT '08:00', voice TEXT NOT NULL DEFAULT 'device' CHECK(voice IN('off','device','approved')),
 ai INTEGER NOT NULL DEFAULT 1 CHECK(ai IN(0,1)), version INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE account(
 id TEXT PRIMARY KEY NOT NULL, dept_id TEXT NOT NULL REFERENCES dept, owner_id TEXT NOT NULL REFERENCES member,
 name TEXT NOT NULL CHECK(length(trim(name)) BETWEEN 1 AND 160), norm TEXT NOT NULL, discriminator TEXT NOT NULL DEFAULT '',
 note TEXT, merged_into TEXT REFERENCES account, archived_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
 CHECK(merged_into IS NULL OR merged_into<>id)
);
CREATE UNIQUE INDEX account_name ON account(dept_id,norm,discriminator) WHERE archived_at IS NULL;
CREATE TABLE alias(
 dept_id TEXT NOT NULL REFERENCES dept,norm TEXT NOT NULL,account_id TEXT NOT NULL REFERENCES account,confirmed_by TEXT NOT NULL REFERENCES member,PRIMARY KEY(dept_id,norm)
);
CREATE TABLE contact(
 id TEXT PRIMARY KEY NOT NULL,account_id TEXT NOT NULL REFERENCES account,display TEXT NOT NULL,job TEXT,
 phone_cipher BLOB,phone_lookup TEXT,archived_at TEXT,version INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX contact_account ON contact(account_id,display);
CREATE TABLE project(
 id TEXT PRIMARY KEY NOT NULL,dept_id TEXT NOT NULL REFERENCES dept,owner_id TEXT REFERENCES member,lead_id TEXT REFERENCES member,
 account_id TEXT REFERENCES account,title TEXT NOT NULL CHECK(length(trim(title)) BETWEEN 1 AND 200),
 buyer_raw TEXT,lot TEXT,code TEXT,region TEXT,amount_fen INTEGER CHECK(amount_fen IS NULL OR (typeof(amount_fen)='integer' AND amount_fen BETWEEN 0 AND 9007199254740991)),
 won_fen INTEGER CHECK(won_fen IS NULL OR (state='won' AND typeof(won_fen)='integer' AND won_fen BETWEEN 0 AND 9007199254740991)), amount_raw TEXT,requirements TEXT,origin TEXT NOT NULL CHECK(origin IN('manual','feed','legacy')),
 kind TEXT NOT NULL CHECK(kind IN('lead','tender','result','intel')),
 state TEXT NOT NULL CHECK(state IN('open','assessing','registered','submitted','won','lost','dropped','cancelled')),
 verification TEXT NOT NULL CHECK(verification IN('pending','checked','changed','withdrawn')),
 raw_text TEXT,source_url TEXT,dedupe_key TEXT,score INTEGER CHECK(score BETWEEN 0 AND 100),score_detail TEXT,
 created_at TEXT NOT NULL,updated_at TEXT NOT NULL,version INTEGER NOT NULL DEFAULT 1,archived_at TEXT,
 CHECK(kind NOT IN ('result','intel') OR (state='open' AND owner_id IS NULL)),
 CHECK(state NOT IN ('registered','submitted','won','lost') OR kind='tender')
);
CREATE INDEX project_list ON project(dept_id,state,updated_at DESC,id);
CREATE INDEX project_mine ON project(owner_id,account_id,archived_at);
CREATE INDEX project_check ON project(dept_id,dedupe_key);
CREATE TABLE dismissal(user_id TEXT NOT NULL REFERENCES member,project_id TEXT NOT NULL REFERENCES project,at TEXT NOT NULL,PRIMARY KEY(user_id,project_id));
CREATE TABLE source_run(
 id TEXT PRIMARY KEY NOT NULL,dept_id TEXT NOT NULL REFERENCES dept,batch TEXT NOT NULL,source TEXT NOT NULL,
 status TEXT NOT NULL CHECK(status IN('queued','running','ok','partial','failed')),
 started_at TEXT NOT NULL,finished_at TEXT,fetched INTEGER NOT NULL DEFAULT 0,matched INTEGER NOT NULL DEFAULT 0,
 added INTEGER NOT NULL DEFAULT 0,changed INTEGER NOT NULL DEFAULT 0,err_code TEXT,UNIQUE(dept_id,batch,source)
);
CREATE TABLE notice(
 id TEXT PRIMARY KEY NOT NULL,dept_id TEXT NOT NULL REFERENCES dept,source TEXT NOT NULL,external_key TEXT NOT NULL,
 rev INTEGER NOT NULL,project_id TEXT NOT NULL REFERENCES project,run_id TEXT NOT NULL REFERENCES source_run,content_hash TEXT NOT NULL,
 url TEXT NOT NULL,body TEXT NOT NULL,published_at TEXT,received_at TEXT NOT NULL,UNIQUE(dept_id,source,external_key,rev)
);
CREATE INDEX notice_proj ON notice(project_id,received_at);
CREATE TABLE milestone(
 id TEXT PRIMARY KEY NOT NULL,project_id TEXT NOT NULL REFERENCES project,notice_id TEXT REFERENCES notice,
 kind TEXT NOT NULL CHECK(kind IN('document','signup','visit','deposit','submit','need','other')),
 due_at TEXT,raw_phrase TEXT NOT NULL,state TEXT NOT NULL CHECK(state IN('candidate','confirmed','done','superseded','void')),
 confirmed_by TEXT REFERENCES member,completed_by TEXT REFERENCES member,completed_at TEXT,receipt_ref TEXT,version INTEGER NOT NULL DEFAULT 1,
 CHECK(state NOT IN('confirmed','done') OR (due_at IS NOT NULL AND confirmed_by IS NOT NULL)),
 CHECK(state<>'done' OR (completed_by IS NOT NULL AND completed_at IS NOT NULL AND (kind<>'deposit' OR length(trim(coalesce(receipt_ref,'')))>0)))
);
CREATE INDEX milestone_next ON milestone(project_id,state,due_at);
CREATE TABLE followup(
 id TEXT PRIMARY KEY NOT NULL,account_id TEXT NOT NULL REFERENCES account,project_id TEXT REFERENCES project,
 owner_id TEXT NOT NULL REFERENCES member,local_day TEXT NOT NULL,period TEXT NOT NULL CHECK(period IN('day','am','pm','exact')),
 due_at TEXT,summary TEXT NOT NULL,state TEXT NOT NULL CHECK(state IN('open','done','cancelled')),version INTEGER NOT NULL DEFAULT 1,
 CHECK((period='exact')=(due_at IS NOT NULL))
);
CREATE UNIQUE INDEX followup_active ON followup(account_id,owner_id) WHERE state='open';
CREATE TABLE activity(
 id TEXT PRIMARY KEY NOT NULL,project_id TEXT REFERENCES project,account_id TEXT REFERENCES account,contact_id TEXT REFERENCES contact,
 actor_id TEXT REFERENCES member,kind TEXT NOT NULL,body TEXT NOT NULL,at TEXT NOT NULL,void_at TEXT,request_id TEXT NOT NULL,
 CHECK(project_id IS NOT NULL OR account_id IS NOT NULL)
);
CREATE INDEX activity_time ON activity(at,actor_id);
CREATE TABLE capture(
 id TEXT PRIMARY KEY NOT NULL,author_id TEXT NOT NULL REFERENCES member,dept_id TEXT NOT NULL REFERENCES dept,
 mode TEXT NOT NULL CHECK(mode IN('lead','account','contact','visit','progress')),raw_text TEXT NOT NULL,fields TEXT NOT NULL,
 provider TEXT NOT NULL,consent_at TEXT,project_id TEXT REFERENCES project,account_id TEXT REFERENCES account,
 state TEXT NOT NULL CHECK(state IN('draft','saved','undone','expired')),created_at TEXT NOT NULL,expires_at TEXT NOT NULL,
 undo_until TEXT,undo_cipher BLOB,version INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE finding(
 id TEXT PRIMARY KEY NOT NULL,project_id TEXT NOT NULL REFERENCES project,topic TEXT NOT NULL,excerpt TEXT NOT NULL,
 basis TEXT NOT NULL,verdict TEXT NOT NULL CHECK(verdict IN('unknown','pass','fail')),reviewer_id TEXT REFERENCES member,
 reviewed_at TEXT,version INTEGER NOT NULL DEFAULT 1,UNIQUE(project_id,topic)
);
CREATE TABLE assessment(
 id TEXT PRIMARY KEY NOT NULL,project_id TEXT NOT NULL REFERENCES project,project_version INTEGER NOT NULL,
 input_digest TEXT NOT NULL,engine TEXT NOT NULL,decision TEXT NOT NULL,payload TEXT NOT NULL,created_at TEXT NOT NULL,
 UNIQUE(project_id,project_version,input_digest,engine)
);
CREATE TABLE outbox(
 id TEXT PRIMARY KEY NOT NULL,dept_id TEXT NOT NULL REFERENCES dept,recipient TEXT REFERENCES member,kind TEXT NOT NULL,
 ref_id TEXT NOT NULL,ref_version INTEGER NOT NULL,uniq TEXT NOT NULL UNIQUE,due_at TEXT NOT NULL,
 state TEXT NOT NULL CHECK(state IN('pending','leased','sent','cancelled','dead')),attempts INTEGER NOT NULL DEFAULT 0,
 lease_until TEXT,last_error TEXT,payload TEXT NOT NULL
);
CREATE INDEX due_jobs ON outbox(state,due_at,lease_until);
CREATE TABLE inbox(
 id TEXT PRIMARY KEY NOT NULL,job_id TEXT NOT NULL UNIQUE REFERENCES outbox,recipient TEXT NOT NULL REFERENCES member,
 created_at TEXT NOT NULL,read_at TEXT,withdrawn_at TEXT
);
CREATE TABLE idempotency(
 actor_id TEXT NOT NULL REFERENCES member,operation TEXT NOT NULL,idem_key TEXT NOT NULL,
 digest TEXT NOT NULL,status INTEGER NOT NULL,reply TEXT NOT NULL,expires_at TEXT NOT NULL,PRIMARY KEY(actor_id,operation,idem_key)
);
CREATE TABLE audit(
 id TEXT PRIMARY KEY NOT NULL,actor_id TEXT REFERENCES member,dept_id TEXT REFERENCES dept,action TEXT NOT NULL,
 object_id TEXT NOT NULL,at TEXT NOT NULL,request_id TEXT NOT NULL,result TEXT NOT NULL,delta_keys TEXT NOT NULL
);
CREATE INDEX audit_at ON audit(dept_id,at);
CREATE TABLE snapshot(
 id TEXT PRIMARY KEY NOT NULL,dept_id TEXT NOT NULL REFERENCES dept,week TEXT NOT NULL,rev INTEGER NOT NULL,
 data TEXT NOT NULL,as_of TEXT NOT NULL,UNIQUE(dept_id,week,rev)
);
CREATE TABLE legacy_link(
 origin TEXT NOT NULL,old_id TEXT NOT NULL,new_id TEXT,disposition TEXT NOT NULL CHECK(disposition IN('ok','hold','ignored')),
 reason TEXT,PRIMARY KEY(origin,old_id)
);
CREATE TABLE event(
 seq INTEGER PRIMARY KEY, dept_id TEXT NOT NULL REFERENCES dept, actor_id TEXT REFERENCES member, entity TEXT NOT NULL, entity_id TEXT NOT NULL,
 event_kind TEXT NOT NULL, version INTEGER NOT NULL, at TEXT NOT NULL, request_id TEXT NOT NULL, payload TEXT NOT NULL,
 UNIQUE(entity,entity_id,version,event_kind)
);
CREATE INDEX event_week ON event(dept_id,at,seq);
CREATE TABLE entitlement(
 order_ref TEXT PRIMARY KEY NOT NULL, action TEXT NOT NULL CHECK(action IN('trial','renew','change','suspend','close')),
 seats INTEGER NOT NULL CHECK(seats>0), old_expiry TEXT, new_expiry TEXT NOT NULL, op_ref TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE transcription(
 id TEXT PRIMARY KEY NOT NULL, member_id TEXT NOT NULL REFERENCES member, provider TEXT NOT NULL, consent_at TEXT NOT NULL,
 expires_at TEXT NOT NULL, used_at TEXT
);
CREATE TABLE lease(name TEXT PRIMARY KEY NOT NULL,owner TEXT NOT NULL,expires_at TEXT NOT NULL);
CREATE TABLE batch_config(
 batch TEXT PRIMARY KEY NOT NULL, dept_id TEXT NOT NULL REFERENCES dept, scheduled_at TEXT NOT NULL, config_version INTEGER NOT NULL, config_json TEXT NOT NULL
);

-- ============ R1.1 多用户与角色：授权表 ============
CREATE TABLE role_grant(
 id TEXT PRIMARY KEY NOT NULL,
 member_id TEXT NOT NULL REFERENCES member(id),
 duty TEXT NOT NULL CHECK(duty IN ('owner','admin','executive','manager','member','contributor','finance')),
 dept_id TEXT REFERENCES dept(id),
 project_id TEXT REFERENCES project(id),
 milestone_id TEXT REFERENCES milestone(id),
 starts_at TEXT NOT NULL,
 ends_at TEXT,
 issued_by TEXT NOT NULL REFERENCES member(id),
 reason TEXT NOT NULL CHECK(length(trim(reason))>0),
 revoked_at TEXT,
 revoked_by TEXT REFERENCES member(id),
 version INTEGER NOT NULL DEFAULT 1,
 CHECK(ends_at IS NULL OR starts_at < ends_at),
 CHECK((revoked_at IS NULL)=(revoked_by IS NULL)),
 CHECK(duty!='owner' OR ends_at IS NULL),
 CHECK(
 (duty IN ('owner','admin','executive') AND dept_id IS NULL AND project_id IS NULL AND milestone_id IS NULL)
 OR (duty IN ('manager','member') AND dept_id IS NOT NULL AND project_id IS NULL AND milestone_id IS NULL)
 OR (duty='contributor' AND dept_id IS NULL AND project_id IS NOT NULL AND milestone_id IS NULL AND ends_at IS NOT NULL)
 OR (duty='finance' AND dept_id IS NULL AND project_id IS NULL AND milestone_id IS NOT NULL AND ends_at IS NOT NULL)
 )
);
CREATE UNIQUE INDEX IF NOT EXISTS single_org_owner ON role_grant(duty) WHERE duty='owner' AND revoked_at IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS active_duty ON role_grant(member_id,duty,coalesce(dept_id,project_id,milestone_id,'')) WHERE revoked_at IS NULL;
CREATE INDEX IF NOT EXISTS grant_subject ON role_grant(member_id,revoked_at,ends_at);
CREATE INDEX IF NOT EXISTS grant_project ON role_grant(project_id) WHERE revoked_at IS NULL;
CREATE INDEX IF NOT EXISTS grant_node ON role_grant(milestone_id) WHERE revoked_at IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS one_finance ON role_grant(milestone_id) WHERE duty='finance' AND revoked_at IS NULL;
CREATE TRIGGER IF NOT EXISTS check_finance BEFORE INSERT ON role_grant
WHEN NEW.duty='finance' AND NOT EXISTS(
  SELECT 1 FROM milestone m JOIN project p ON p.id=m.project_id
  WHERE m.id=NEW.milestone_id AND m.kind='deposit' AND m.state='confirmed'
  AND p.archived_at IS NULL AND p.verification='checked' AND p.state IN ('assessing','registered','submitted'))
BEGIN SELECT RAISE(ABORT,'INELIGIBLE_DEPOSIT'); END;
CREATE TRIGGER IF NOT EXISTS immutable_duty BEFORE UPDATE OF duty,member_id,dept_id,project_id,milestone_id,starts_at,ends_at,issued_by ON role_grant
BEGIN SELECT RAISE(ABORT,'REVOKE_AND_REISSUE'); END;
CREATE TABLE IF NOT EXISTS access_request(
 id TEXT PRIMARY KEY NOT NULL,
 action TEXT NOT NULL CHECK(action IN ('grant','owner_transfer','handover','suspend','revoke')),
 requested_by TEXT NOT NULL REFERENCES member(id), subject_id TEXT NOT NULL REFERENCES member(id),
 payload TEXT NOT NULL, status TEXT NOT NULL CHECK(status IN ('pending','applied','rejected','expired','cancelled')),
 decided_by TEXT REFERENCES member(id), decision_note TEXT, request_id TEXT NOT NULL UNIQUE,
 created_at TEXT NOT NULL,expires_at TEXT NOT NULL,decided_at TEXT,
 version INTEGER NOT NULL DEFAULT 1,CHECK(expires_at>created_at)
);
CREATE INDEX IF NOT EXISTS request_queue ON access_request(status,expires_at);

PRAGMA user_version=2;
COMMIT;
