"""演示数据：全部标注“演示”，不代表学校真实政策。

种子数据通过业务服务写入，因此分块、向量、发布状态与真实上传路径一致。
"""
from __future__ import annotations

import tempfile
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from uuid import uuid4

from sqlalchemy import select

from app.auth.service import Actor, hash_password
from app.community import service as chat
from app.conversations import service as conversations
from app.core.clock import clock
from app.core.db import SessionLocal
from app.db.models import (
    ChatRoom,
    DailyCheckin,
    Document,
    FocusInterval,
    FocusSession,
    StudyPlan,
    StudyTask,
    User,
)

LOCAL_TZ = ZoneInfo("Asia/Shanghai")


def _utc(local_dt: datetime) -> datetime:
    """演示数据按本地时间构造，落库统一转 UTC 朴素时间，与业务写入保持一致。"""
    return local_dt.astimezone(timezone.utc).replace(tzinfo=None)
from app.knowledge import service as knowledge

DOCS: list[dict] = [
    {
        "title": "重庆文理学院本科生学籍管理规定（演示）",
        "group": "学籍管理规定",
        "category": "学籍管理",
        "grades": ["2023级"],
        "effective": "2023-09-01",
        "file": """# 重庆文理学院本科生学籍管理规定（演示）

## 第一章 入学与注册

新生持录取通知书和学校规定的有关证件，按期到校办理入学手续。因故不能按期入学者，应当向所在二级学院请假，请假时间一般不超过两周。未请假或者请假逾期者，除因不可抗力等正当事由以外，视为放弃入学资格。

每学期开学时，学生应当按学校规定办理注册手续。未按学校规定缴纳学费或者其他不符合注册条件的不予注册。家庭经济困难的学生可以申请贷款或者其他形式资助，办理有关手续后注册。

## 第二章 课程考核与成绩记载

学生应当参加学校教育教学计划规定的课程和各种教育教学环节的考核，考核成绩记入成绩册，并归入本人档案。

课程考核成绩由平时成绩和期末考试成绩组成。平时成绩根据考勤、作业、实验、课堂讨论等情况评定，平时成绩占课程总成绩的比例原则上不超过百分之四十。

学生每学期修读的课程总学分原则上不超过三十学分。学有余力的学生可以申请修读辅修专业或者双学位。

无故缺课累计超过某门课程教学时数三分之一者，不得参加该课程的考核，该课程成绩记为不合格，应当重修。

## 第三章 休学与复学

学生可以分阶段完成学业。因患病、创业、参军等原因需要休学的，应当提出书面申请，经二级学院审核、学校批准后办理休学手续。

休学一般以一年为期，累计不得超过两年。休学期满应当于开学前提出复学申请，经学校复查合格后方可复学。

## 第四章 毕业与结业

学生在学校规定学习年限内，修完教育教学计划规定内容，成绩合格，达到学校毕业要求的，准予毕业，发给毕业证书。

学生在学校规定学习年限内，修完教育教学计划规定内容，但未达到学校毕业要求的，准予结业，发给结业证书。
""",
    },
    {
        "title": "重庆文理学院本科生学籍管理规定（2024 级修订·演示）",
        "group": "学籍管理规定",
        "category": "学籍管理",
        "grades": ["2024级"],
        "effective": "2024-09-01",
        "file": """# 重庆文理学院本科生学籍管理规定（2024 级修订·演示）

## 修订说明

本版本自 2024 级学生起施行，2023 级及以前年级继续适用原规定。两个版本在课程学分上限与平时成绩比例上存在差异，请按本人年级查阅对应版本。

## 课程考核与成绩记载

课程考核成绩由平时成绩和期末考试成绩组成。平时成绩根据考勤、作业、实验、课堂讨论等情况评定，平时成绩占课程总成绩的比例原则上不超过百分之五十。

学生每学期修读的课程总学分原则上不超过三十二学分。学业预警学生每学期修读学分不超过二十四学分。

无故缺课累计超过某门课程教学时数四分之一者，不得参加该课程的考核。

## 学业预警

学生一学期取得的学分低于所选课程总学分二分之一的，给予学业预警，由二级学院安排学业导师进行帮扶。

连续两个学期受到学业预警的，应当降级或者跟班试读。

## 毕业与学位

符合毕业条件且平均学分绩点达到学校规定要求的学生，可申请学士学位。具体绩点要求以当年学位授予实施细则为准。
""",
    },
    {
        "title": "重庆文理学院国家奖学金评审办法（演示）",
        "category": "奖助学金",
        "departments": ["人工智能学院"],
        "grades": ["2023级", "2024级"],
        "file": """# 重庆文理学院国家奖学金评审办法（演示）

## 奖励标准与名额

国家奖学金由中央政府出资设立，用于奖励特别优秀的全日制本科学生。奖励标准为每人每年八千元，并颁发国家统一印制的荣誉证书。

名额按重庆市学生资助管理中心下达的指标执行，学校按各二级学院在校生人数比例分配。

## 申请条件

申请国家奖学金的学生应当同时具备以下条件：具有中华人民共和国国籍；热爱祖国，拥护中国共产党的领导；遵守宪法和法律，遵守学校规章制度；诚实守信，道德品质优良；在校期间学习成绩优异，创新能力、社会实践、综合素质等方面特别突出。

学习成绩排名与综合考评排名均位于前百分之十，且没有不及格科目，可以申请国家奖学金。排名范围由各二级学院根据专业人数确定。

## 评审程序

国家奖学金每学年评审一次，实行等额评审，坚持公开、公平、公正、择优的原则。

评审程序包括学生个人申请、班级民主评议、二级学院初评公示、学校学生资助管理中心复核、学校评审领导小组审定。

申请材料包括国家奖学金申请审批表、加盖教务处公章的成绩单、获奖证书复印件和个人陈述。个人陈述应当如实说明学业表现与主要事迹。

## 发放与限制

国家奖学金一次性发放给获奖学生。同一学年内，获得国家奖学金的学生不能同时获得国家励志奖学金，但可以同时获得校内奖学金。
""",
    },
    {
        "title": "重庆文理学院毕业设计（论文）管理办法（演示）",
        "category": "毕业设计",
        "departments": [],
        "grades": [],
        "file": """# 重庆文理学院毕业设计（论文）管理办法（演示）

## 选题与开题

毕业设计（论文）选题应当符合专业培养目标，体现综合训练的基本要求。选题工作原则上在第七学期结束前完成。

开题报告应当在第八学期开学后四周内完成，字数不少于三千字，内容包括研究背景、研究内容、技术路线、进度安排和参考文献。

## 中期检查

二级学院应当在第八学期第十周前后组织中期检查，检查内容包括任务完成进度、存在问题与后续安排。中期检查不合格的，应当限期整改。

## 撰写规范

毕业设计（论文）应当包含摘要、关键词、目录、正文、参考文献和致谢等部分。正文一般不少于八千字，具体字数要求由各专业制定。

引用他人成果应当注明出处，参考文献著录格式执行国家标准。学校使用论文查重系统进行检测。

## 查重与答辩

毕业设计（论文）查重重复率超过百分之三十的，不得参加答辩，应当修改后重新检测。

答辩委员会由不少于三名具有中级以上职称的教师组成，其中应当有一名具有高级职称的教师。答辩过程应当有记录。

毕业设计（论文）成绩由指导教师评分、评阅教师评分和答辩成绩三部分组成，分别占百分之四十、百分之二十和百分之四十。

## 成绩与归档

毕业设计（论文）成绩按优秀、良好、中等、及格、不及格五级记分。优秀比例一般不超过本专业学生人数的百分之二十。

学生应当在答辩后按要求提交电子版和纸质版论文，由二级学院统一归档。
""",
    },
    {
        "title": "重庆文理学院图书馆借阅规则（演示）",
        "category": "综合",
        "departments": [],
        "grades": [],
        "file": """# 重庆文理学院图书馆借阅规则（演示）

## 借阅权限

本科生凭校园卡借阅图书，每次可借阅图书十册，借期为三十天。

研究生每次可借阅图书二十册，借期为六十天。教职工借阅册数与借期按人事处备案的岗位类别执行。

## 续借与预约

所借图书在无人预约的情况下可以续借一次，续借期限为十五天。续借应当在到期前通过图书馆网站或者自助借还机办理。

已被他人借出的图书可以预约，预约到馆后保留三天，逾期未取视为放弃。

## 逾期与赔偿

逾期未还图书按每册每天零点一元计收滞纳金，单册滞纳金累计不超过该书原价。

图书污损、丢失的，应当购买相同版本图书赔偿；无法购买的，按图书原价的两倍赔偿。

## 开放时间

阅览室开放时间为每日八点至二十二点，法定节假日开放时间另行通知。考试周期间自习区延长至二十三点。

图书馆电子资源通过校园网访问，校外访问需使用学校统一的校外访问系统。
""",
    },
    {
        "title": "重庆文理学院校园办事指南（演示）",
        "category": "综合",
        "departments": [],
        "grades": [],
        "file": """# 重庆文理学院校园办事指南（演示）

## 在读证明

在读证明分中文版与英文版。中文版在教务系统「证明开具」模块在线提交，填写用途与份数，经学院教务秘书审核后，到行政楼一楼自助打印终端刷身份证打印，自动加盖教务公章。审核一般需要一到两个工作日，自助终端开放时间为工作日八点半至十七点半。英文版需选择英文模板，审核通过后到教务处人工盖章，另需两个工作日。办理材料：本人身份证或校园卡；委托他人办理的，还需委托书和代办人身份证。

## 成绩单打印

中文成绩单可在自助打印终端直接打印，也可在教务系统申请后打印。英文成绩单需在教务系统提交翻译审核，审核通过后到教务处盖章。打印前请确认课程成绩已全部录入；对成绩有异议的，应先向开课学院申请复核。自助终端支持校园卡或身份证，收费标准以终端提示为准。

## 请假与销假

请假三天以内含三天，由辅导员审批；三天以上至两周，由二级学院分管学生工作的负责人审批；两周以上报学生处备案。请假应事前通过学工系统提交申请，写明事由、起止时间与联系方式，病假还需附医院证明。请假结束后应在一天内登录系统销假；未按时销假的，按无故缺勤处理。突发疾病或紧急情况可先电话报告辅导员，事后补办手续。

## 补办学生证

学生证遗失后，应先在学校主页或学工系统挂失，防止被冒用；然后携带本人身份证和一张一寸免冠照片，到学生处学生事务大厅填写补办申请表。补办一般需要三到五个工作日，领取时需本人签字。需要火车票学生优惠卡的，在补办时一并申请；优惠卡每年充值一次，地点为学生事务大厅。

## 宿舍报修

宿舍水电、家具、门窗、网络等维修，可通过后勤报修系统或宿舍楼值班室登记。报修时请写明楼栋、房间号、故障现象与联系电话。一般维修在二十四小时内响应；水管爆裂、停电等紧急情况，请直接联系宿舍值班室或后勤维修电话。网络故障先由网络信息中心排查，寝室自购路由器不在免费维修范围内。

## 费用报销

医药费、活动经费等报销，需填写报销单，附正规发票、费用明细和相关审批材料；活动经费还须附活动方案与签到表。报销材料先由所在学院或部门负责人签字，再送财务处审核。财务处一般每周集中审核一次，审核通过后打入本人银行卡。发票抬头应为重庆文理学院，个人消费发票不予报销。

## 户口迁移

新生户口迁移遵循自愿原则。需要迁入的，入学时提交户口迁移证、身份证复印件和录取通知书，由保卫处统一办理。迁出时，凭毕业证或退学证明到保卫处领取常住人口登记表，再到派出所办理迁出手续。户口在校期间一般不得随意迁出，具体以保卫处通知为准。

## 奖学金申请

国家奖学金、国家励志奖学金和校内奖学金每学年评审一次。申请国家奖学金要求学习成绩排名与综合考评排名均位于前百分之十，且无不及格科目；申请国家励志奖学金要求家庭经济困难且成绩优秀。申请材料包括申请审批表、加盖教务处公章的成绩单、获奖证书复印件和个人陈述。评审程序为学生申请、班级民主评议、学院初评公示、学校复核与审定。同一学年内，国家奖学金与国家励志奖学金不能同时获得。
""",
    },
    {
        "title": "重庆文理学院第二课堂学分实施办法（待审核·演示）",
        "category": "培养方案",
        "departments": [],
        "grades": [],
        "file": """# 重庆文理学院第二课堂学分实施办法（演示）

## 总则

第二课堂是第一课堂的延伸。本科生在校期间须修满四个第二课堂学分方可毕业。

## 学分构成

第二课堂学分由思想政治与道德修养、社会实践与志愿服务、学术科技与创新创业、文化艺术与身心发展四个模块组成，每个模块至少修满零点五学分。

## 认定程序

学生通过学校第二课堂管理系统提交活动记录与证明材料，由二级学院团委审核认定。同一活动不得重复计分。

## 附则

本办法自公布之日起施行，由校团委负责解释。
""",
        "publish": False,
    },
]

PERSONAL_DOC = """# 数据结构期末复习提纲（演示）

## 线性表

顺序表支持随机访问，按下标访问的时间复杂度为 O(1)；插入和删除平均需要移动一半元素，时间复杂度为 O(n)。

单链表插入和删除只需修改指针，时间复杂度为 O(1)，但查找第 i 个元素需要 O(n)。

## 栈与队列

栈是后进先出的线性表，常用于表达式求值、括号匹配和函数调用。

队列是先进先出的线性表，循环队列用取模运算解决假溢出问题，队满条件通常为 (rear + 1) % maxsize == front。

## 树与二叉树

二叉树的前序遍历顺序为根、左、右，中序遍历为左、根、右，后序遍历为左、右、根。

完全二叉树按层序编号后，结点 i 的左孩子编号为 2i，右孩子编号为 2i+1，双亲编号为 i/2 向下取整。

## 图

邻接矩阵适合稠密图，空间复杂度为 O(n^2)；邻接表适合稀疏图，空间复杂度为 O(n+e)。

Dijkstra 算法用于求单源最短路径，不能处理负权边；Floyd 算法可以求任意两点间最短路径，时间复杂度为 O(n^3)。
"""


def _actor(user: User) -> Actor:
    return Actor(
        user_id=user.id,
        role=user.role,
        session_id=0,
        status=user.status,
        username=user.username,
        display_name=user.display_name,
        department=user.department,
        grade=user.grade,
        school_id=user.school_id,
    )


def seed_demo_data() -> None:
    db = SessionLocal()
    try:
        if db.scalar(select(User).limit(1)) is not None:
            return

        admin = User(
            username="admin",
            password_hash=hash_password("admin123456"),
            role="admin",
            display_name="平台管理员",
            department="教务处",
            grade="",
        )
        student_a = User(
            username="2023001",
            password_hash=hash_password("student123456"),
            role="student",
            display_name="林知远",
            department="人工智能学院",
            grade="2023级",
        )
        student_b = User(
            username="2024002",
            password_hash=hash_password("student123456"),
            role="student",
            display_name="苏雨桐",
            department="经济管理学院",
            grade="2024级",
        )
        db.add_all([admin, student_a, student_b])
        db.commit()

        from app.db.models import School
        if db.get(School, 3442) is None:
            db.add(School(id=3442, code="3442", name="重庆文理学院", province="重庆", city="重庆"))
            db.commit()
        room = chat.ensure_community_rooms(db, 3442)[0]

        admin_actor = _actor(admin)
        with tempfile.TemporaryDirectory() as tmp:
            groups: dict[str, int] = {}
            for spec in DOCS:
                path = Path(tmp) / f"{spec['title']}.md"
                path.write_text(spec["file"], encoding="utf-8")
                version_ids = []
                # 同一 group 的多个文件归入同一逻辑文档，用来演示「多版本按年级并存」：
                # v1 覆盖 2023 级、v2 覆盖 2024 级，两版同时处于已发布状态。
                try:
                    result = knowledge.ingest_document(
                        admin_actor,
                        db,
                        filename=path.name,
                        content=path.read_bytes(),
                        title=spec["title"],
                        category=spec["category"],
                        scope="campus",
                        document_id=groups.get(spec.get("group", "")),
                        publisher="重庆文理学院（演示）",
                        source_url="",
                        published_at=None,
                        effective_at=spec.get("effective"),
                        expires_at=None,
                        departments=spec.get("departments", []),
                        grades=spec.get("grades", []),
                    )
                    if spec.get("group"):
                        groups[spec["group"]] = result["document"]["id"]
                    version_ids.append(result["version"]["id"])
                    if spec.get("publish", True):
                        knowledge.publish_version(admin_actor, db, result["version"]["id"], [])
                except Exception as exc:  # noqa: BLE001
                    print(f"[seed] 跳过 {spec['title']}: {exc}")

        # 个人资料
        actor_a = _actor(student_a)
        actor_b = _actor(student_b)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "数据结构期末复习提纲（演示）.md"
            path.write_text(PERSONAL_DOC, encoding="utf-8")
            knowledge.ingest_document(
                actor_a,
                db,
                filename=path.name,
                content=path.read_bytes(),
                title="数据结构期末复习提纲（演示）",
                category="课程资料",
                scope="personal",
                document_id=None,
                publisher="本人上传",
                source_url="",
                published_at=None,
                effective_at=None,
                expires_at=None,
                departments=[],
                grades=[],
            )

        today = clock.local_date()
        plan = StudyPlan(
            client_uuid=str(uuid4()),
            owner_id=student_a.id,
            title="数据结构期末复习",
            goal="覆盖线性表、树、图与排序算法，完成两套真题。",
            start_date=today - timedelta(days=1),
            end_date=today + timedelta(days=6),
            daily_minutes=90,
        )
        db.add(plan)
        db.flush()
        tasks = [
            StudyTask(
                client_uuid=str(uuid4()),
                owner_id=student_a.id,
                plan_id=plan.id,
                title="复习二叉树遍历与完全二叉树性质",
                scheduled_date=today,
                estimated_minutes=45,
                priority="high",
            ),
            StudyTask(
                client_uuid=str(uuid4()),
                owner_id=student_a.id,
                plan_id=plan.id,
                title="完成图论章节习题 1–10",
                scheduled_date=today,
                estimated_minutes=45,
                priority="normal",
            ),
            StudyTask(
                client_uuid=str(uuid4()),
                owner_id=student_a.id,
                plan_id=plan.id,
                title="整理排序算法复杂度对比表",
                scheduled_date=today + timedelta(days=1),
                estimated_minutes=30,
                priority="normal",
            ),
            StudyTask(
                client_uuid=str(uuid4()),
                owner_id=student_a.id,
                plan_id=None,
                title="提交毕业设计开题报告初稿",
                scheduled_date=today + timedelta(days=2),
                estimated_minutes=60,
                priority="high",
            ),
        ]
        db.add_all(tasks)
        db.commit()

        # 连续打卡两天，今天尚未打卡：用来说明“截至昨日”的连续口径
        for offset in (2, 1):
            db.add(
                DailyCheckin(
                    client_uuid=str(uuid4()),
                    user_id=student_a.id,
                    local_date=today - timedelta(days=offset),
                    note="按计划完成了当天的复习任务。" if offset == 1 else "",
                )
            )
        db.commit()

        # 三天专注记录：让「每日专注」图表与汇总在首次打开就有真实来源，且按本地自然日归属
        for offset, start_clock, minutes, task_index in (
            (2, time(19, 0), 45, 0),
            (1, time(20, 0), 25, 1),
            (0, time(9, 30), 50, 0),
        ):
            start_local = datetime.combine(today - timedelta(days=offset), start_clock, tzinfo=LOCAL_TZ)
            end_local = start_local + timedelta(minutes=minutes)
            session = FocusSession(
                client_uuid=str(uuid4()),
                owner_id=student_a.id,
                task_id=tasks[task_index].id,
                status="completed",
                target_minutes=minutes,
                started_at=_utc(start_local),
                ended_at=_utc(end_local),
                accumulated_seconds=minutes * 60,
            )
            db.add(session)
            db.flush()
            db.add(
                FocusInterval(
                    session_id=session.id,
                    owner_id=student_a.id,
                    start_at=_utc(start_local),
                    end_at=_utc(end_local),
                )
            )
        db.commit()

        # 预置两条校园问答：管理端「问答记录」首次打开就有可核查的引用与检索明细
        for asker, question, key in (
            (actor_a, "国家奖学金的奖励标准是多少？", "seed-qa-1"),
            (actor_b, "图书馆可以续借多久？", "seed-qa-2"),
        ):
            conv = conversations.create_conversation(asker, db, "campus", question)
            conversations.send_message(asker, db, conv["id"], question, key)

        # 预置「知识缺口」样本：这些主题没有已发布资料覆盖，会走真实拒答链路，
        # 管理端知识缺口页因此有可核查的真实聚合数据，而不是前端假数据。
        for asker, question, key in (
            (actor_a, "第二课堂学分怎么认定？", "seed-gap-1"),
            (actor_b, "第二课堂学分怎么认定？", "seed-gap-2"),
            (actor_a, "宿舍水电费在哪里缴纳？", "seed-gap-3"),
            (actor_b, "校医院周末可以看病吗？", "seed-gap-4"),
        ):
            conv = conversations.create_conversation(asker, db, "campus", question)
            conversations.send_message(asker, db, conv["id"], question, key)

        chat.persist_message(_actor(student_b), db, room.id, "今晚八点有人在图书馆三楼自习吗？可以一起过一遍线性代数。", None, "seed-1")
        chat.persist_message(_actor(student_a), db, room.id, "我在，八点见。我把数据结构的复习提纲也带上。", None, "seed-2")
        chat.persist_message(_actor(student_b), db, room.id, "好，那我占两个靠窗的位置。", None, "seed-3")

        print("[seed] 演示数据已写入")
    finally:
        db.close()
