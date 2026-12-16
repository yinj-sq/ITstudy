# -*- coding: utf-8 -*-
"""真实浏览器逐页验收 + 本轮新增功能验收（2026-12-16）。

隔离库 itstudy_e2e + 真实 Edge（Playwright）：
- 管理员/教师/学生三端主要页面逐页打开：HTTP < 500 且页面 JS 异常为 0；
- 管理员健康页展示数据库迁移引擎；
- 教师个人题库「题篮」收藏 -> 题篮页可见 -> 导出入口存在；
- 教师「解析复核」队列页面可用；
- 学生在在线考试页看到「本题作答信心」并选择，交卷后答题行为落库。

运行：venv/Scripts/python.exe -X utf8 tools/e2e_browser_acceptance.py
"""
import io
import os
import sys
import threading
import time
import uuid

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
os.environ['DB_NAME'] = 'itstudy_e2e'
os.environ['CACHE_DIR'] = os.path.join(os.getcwd(), 'data', 'cache_e2e_accept')
os.environ.setdefault('DB_HOST', 'localhost')
os.environ.setdefault('DB_PORT', '5432')
os.environ.setdefault('DB_USER', 'postgres')
os.environ.setdefault('DB_PASS', '@@')
os.environ['SECRET_KEY'] = 'e2e-browser-accept'
sys.path.insert(0, os.getcwd())

from app import create_app  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models import (AdminAccount, AnswerBehavior, AttendanceLeave,  # noqa: E402
                        AttendancePeriodMark, AttendanceRecord, Class,
                        ClassroomSession, Exam, ExamAttempt, ExamQuestion,
                        Question, Result, Student, Teacher)
from e2e_common import assert_isolated_db, reset_shared_state  # noqa: E402

app = create_app()
assert_isolated_db(app)
reset_shared_state(app)

SFX = uuid.uuid4().hex[:8]
PASSWORD = 'Accept123456'
ADMIN = f'__ba_admin_{SFX}'
TEACHER = f'__ba_teacher_{SFX}'
STUDENT = f'__ba_stu_{SFX}'
CLASS_NAME = f'__ba_cls_{SFX}'
Q_CONTENT = f'__ba_题篮验收题_{SFX}'
EXAM_NAME = f'__ba_exam_{SFX}'
PORT = 5062
BASE = f'http://127.0.0.1:{PORT}'
FAILED = []


def show(name, ok, detail=''):
    if not ok:
        FAILED.append(name)
    print(('✓' if ok else '✗') + f' {name}' + (f' | {detail}' if detail else ''))


def cleanup():
    with app.app_context():
        qids = [q.id for q in Question.query.filter(
            Question.content.like('__ba_%')).all()]
        eids = [e.id for e in Exam.query.filter(
            Exam.name.like('__ba_%')).all()]
        sids = [s.id for s in Student.query.filter(
            Student.student_number.like('__ba_%')).all()]
        if sids:
            AnswerBehavior.query.filter(
                AnswerBehavior.student_id.in_(sids)).delete(
                    synchronize_session=False)
            AttendanceRecord.query.filter(
                AttendanceRecord.student_id.in_(sids)).delete(
                    synchronize_session=False)
            AttendanceLeave.query.filter(
                AttendanceLeave.student_id.in_(sids)).delete(
                    synchronize_session=False)
            AttendancePeriodMark.query.filter(
                AttendancePeriodMark.student_id.in_(sids)).delete(
                    synchronize_session=False)
        if eids:
            AnswerBehavior.query.filter(
                AnswerBehavior.exam_id.in_(eids)).delete(
                    synchronize_session=False)
            ExamAttempt.query.filter(ExamAttempt.exam_id.in_(eids)).delete(
                synchronize_session=False)
            Result.query.filter(Result.exam_id.in_(eids)).delete(
                synchronize_session=False)
            ExamQuestion.query.filter(ExamQuestion.exam_id.in_(eids)).delete(
                synchronize_session=False)
        if qids:
            from app.models import (QuestionAnalysisReview,
                                    QuestionBasketItem)
            QuestionAnalysisReview.query.filter(
                QuestionAnalysisReview.question_id.in_(qids)).delete(
                    synchronize_session=False)
            QuestionBasketItem.query.filter(
                QuestionBasketItem.question_id.in_(qids)).delete(
                    synchronize_session=False)
            Question.query.filter(Question.id.in_(qids)).delete(
                synchronize_session=False)
        Exam.query.filter(Exam.name.like('__ba_%')).delete(
            synchronize_session=False)
        Student.query.filter(Student.student_number.like('__ba_%')).delete(
            synchronize_session=False)
        for cls in Class.query.filter(Class.name.like('__ba_%')).all():
            ClassroomSession.query.filter_by(class_id=cls.id).delete(
                synchronize_session=False)
            AttendanceRecord.query.filter_by(class_id=cls.id).delete(
                synchronize_session=False)
            AttendanceLeave.query.filter_by(class_id=cls.id).delete(
                synchronize_session=False)
            AttendancePeriodMark.query.filter_by(class_id=cls.id).delete(
                synchronize_session=False)
            Class.query.filter_by(id=cls.id).delete(synchronize_session=False)
        Teacher.query.filter(Teacher.username.like('__ba_%')).delete(
            synchronize_session=False)
        AdminAccount.query.filter(AdminAccount.username.like('__ba_%')).delete(
            synchronize_session=False)
        db.session.commit()


cleanup()
IDS = {}
try:
    with app.app_context():
        cls = Class(name=CLASS_NAME)
        teacher = Teacher(username=TEACHER, display_name='验收教师')
        teacher.set_password(PASSWORD)
        stu = Student(name='验收学生', student_number=STUDENT,
                      student_class=CLASS_NAME, has_changed_password=True,
                      is_activated=True)
        stu.set_password(PASSWORD)
        admin = AdminAccount(username=ADMIN, display_name='验收管理员')
        admin.set_password(PASSWORD)
        db.session.add_all([cls, teacher, stu, admin])
        db.session.flush()
        stu.class_id = cls.id
        db.session.add(ClassroomSession(class_id=cls.id, is_active=True))
        q = Question(question_type='single', content=Q_CONTENT,
                     options='A. 2|B. 3', answer='A', score=10,
                     owner_teacher_id=teacher.id, knowledge_point='算法',
                     difficulty=0.8)
        exam = Exam(name=EXAM_NAME, is_active=True, is_visible=True,
                    is_enabled=True, is_collected=False, duration=60,
                    allow_view_results=True, teacher_id=teacher.id)
        db.session.add_all([q, exam])
        db.session.flush()
        db.session.add(ExamQuestion(exam_id=exam.id, question_id=q.id,
                                    position=0))
        db.session.commit()
        IDS = {'cls': cls.id, 'teacher': teacher.id, 'stu': stu.id,
               'q': q.id, 'exam': exam.id}

    threading.Thread(
        target=lambda: __import__('waitress').serve(
            app, host='127.0.0.1', port=PORT, threads=8),
        daemon=True).start()
    time.sleep(1.5)

    from playwright.sync_api import sync_playwright

    PAGE_ERRORS = []

    def new_page(browser):
        ctx = browser.new_context(base_url=BASE,
                                  viewport={'width': 1440, 'height': 900})
        page = ctx.new_page()
        page.on('pageerror', lambda e: PAGE_ERRORS.append(str(e)))
        return ctx, page

    def login_student(page):
        page.goto('/')
        page.fill('input[name="student_number"]', STUDENT)
        page.fill('input[name="password"]', PASSWORD)
        page.locator('form').filter(
            has=page.locator('input[name="student_number"]')).locator(
            'button[type="submit"]').click()
        page.wait_for_url('**/student/home*', timeout=15000)

    def login_teacher(page):
        page.goto('/teacher/login')
        mode = page.locator('#readonlyMode')
        if mode.count() and mode.is_enabled() and mode.is_checked():
            mode.uncheck()
        page.fill('input[name="username"]', TEACHER)
        page.fill('input[name="password"]', PASSWORD)
        page.locator('form').filter(
            has=page.locator('input[name="username"]')).locator(
            'button[type="submit"]').click()
        page.wait_for_url('**/teacher/**', timeout=15000)

    def login_admin(page):
        page.goto('/admin/login')
        page.fill('input[name="username"]', ADMIN)
        page.fill('input[name="password"]', PASSWORD)
        page.locator('form').filter(
            has=page.locator('input[name="username"]')).locator(
            'button[type="submit"]').click()
        page.wait_for_url('**/admin/**', timeout=15000)

    def sweep(page, role, paths):
        bad = []
        for path in paths:
            PAGE_ERRORS.clear()
            try:
                resp = page.goto(BASE + path, wait_until='load', timeout=30000)
                status = resp.status if resp else 0
            except Exception as exc:  # noqa: BLE001
                bad.append(f'{path}: {exc}')
                continue
            if status >= 500:
                bad.append(f'{path}: HTTP {status}')
            elif PAGE_ERRORS:
                bad.append(f'{path}: JS {PAGE_ERRORS[:1]}')
        show(f'{role}逐页打开（{len(paths)} 页，无 5xx/无 JS 异常）',
             not bad, '; '.join(bad[:5]))

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel='msedge', headless=True)

            # ── 学生端页面 ──
            sctx, sp = new_page(browser)
            login_student(sp)
            sweep(sp, '学生端', [
                '/student/home', '/study', '/exam', '/student/homework',
                '/student/drive', '/groups', '/notifications',
                '/change-password', '/student/wrong-questions',
                '/student/knowledge', '/student/leave', '/app',
            ])
            # 在线考试：信心下拉 + 提交后行为落库
            sp.goto(f'/online_exam/{IDS["exam"]}')
            sp.wait_for_selector('.behavior-confidence', timeout=15000)
            show('在线考试页注入「本题作答信心」下拉',
                 sp.locator('.behavior-confidence').count() >= 1)
            sp.locator('.behavior-confidence').first.select_option('5')
            sp.locator(f'input[name="{IDS["q"]}"]').first.check()
            sp.locator('#submit-exam').click()
            sp.wait_for_selector('#confirmSubmit', timeout=8000)
            sp.locator('#confirmSubmit').click()
            sp.wait_for_url('**/result/*', timeout=15000)
            ok_behavior = False
            for _ in range(25):
                with app.app_context():
                    row = AnswerBehavior.query.filter_by(
                        student_id=IDS['stu'], exam_id=IDS['exam'],
                        question_id=IDS['q']).first()
                    if row is not None and row.confidence == 5:
                        ok_behavior = True
                        break
                time.sleep(0.2)
            show('交卷后答题行为（信心/耗时/修改次数）已落库',
                 ok_behavior, locals().get('row'))
            sctx.close()

            # ── 教师端页面 + 新功能 ──
            tctx, tp = new_page(browser)
            login_teacher(tp)
            sweep(tp, '教师端', [
                '/teacher/resources', '/teacher/student-drive',
                '/teacher/teaching-sessions', '/teacher/questions',
                '/teacher/questions/basket', '/teacher/analysis_review',
                '/teacher/ai_config', '/teacher/schedule',
                '/admin/classroom', '/admin/homework',
            ])
            tp.goto('/teacher/questions')
            btn = tp.locator('form button:has-text("题篮")').first
            if btn.count():
                btn.click()
                tp.wait_for_load_state('load')
            tp.goto('/teacher/questions/basket')
            basket_html = tp.content()
            show('教师题篮收藏后题篮页可见',
                 Q_CONTENT in basket_html or SFX in basket_html)
            show('题篮页提供导出 Excel 入口',
                 tp.locator('a:has-text("导出题篮")').count() >= 1)
            tp.goto('/teacher/analysis_review')
            review_html = tp.content()
            show('教师解析复核队列页面可用',
                 '解析复核' in review_html and Q_CONTENT in review_html)
            tctx.close()

            # ── 管理员端页面 ──
            actx, ap = new_page(browser)
            login_admin(ap)
            sweep(ap, '管理端', [
                '/admin/dashboard', '/admin/resources', '/admin/questions',
                '/admin/questions/basket', '/admin/exams',
                '/admin/exams/auto_compose', '/admin/announcements',
                '/admin/health', '/admin/plugins', '/admin/attendance',
                '/admin/backup', '/admin/ai_config', '/admin/students',
                '/admin/teacher_account', '/admin/logs',
                '/admin/statistics', '/admin/schedule',
                '/admin/class_schedule', '/admin/classroom', '/admin/groups',
                '/admin/online_students', '/admin/student-drive',
                '/admin/python_logs',
            ])
            ap.goto('/admin/health')
            health_html = ap.content()
            show('系统健康页展示数据库迁移引擎',
                 'alembic' in health_html and '数据库迁移引擎' in health_html)
            ap.goto('/admin/questions/basket')
            show('管理员题篮页可用', '题篮' in ap.content())
            actx.close()
            browser.close()
    finally:
        pass
finally:
    cleanup()

print()
print(f'══ 浏览器逐页与新增功能验收：{"全部通过" if not FAILED else f"{len(FAILED)} 项失败：{FAILED}"} ══')
sys.exit(1 if FAILED else 0)
