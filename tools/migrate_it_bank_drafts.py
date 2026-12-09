# -*- coding: utf-8 -*-
"""一次性迁移（V6.2.1）：清除早期试导入草稿，导入校对后的正式题库。

- 只对当前本机项目库 itstudy 生效；
- 迁移前用 pg_dump 在本机 instance/（不入 Git）留一份数据库安全备份；
- 删除前核对草稿数量、来源前缀、无试卷引用、无学生作答；
- 正式题库由 it_bank_import 导入（幂等、事务锁），随后核对题量与授权。
"""
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault('ITSTUDY_SKIP_IT_BANK_IMPORT', '1')
os.environ.setdefault('ITSTUDY_SKIP_GAOKAO_IMPORT', '1')

DRAFT_PREFIX = '信息科技·'
DRAFT_COUNT = 1810


def _pg_dump():
    found = shutil.which('pg_dump')
    if found:
        return found
    for path in sorted(Path(r'C:\Program Files\PostgreSQL').glob('*/bin/pg_dump.exe'),
                       reverse=True):
        return str(path)
    raise RuntimeError('未找到 pg_dump，无法创建迁移前备份')


def main():
    from app import create_app
    from app.config import Config
    from app.extensions import db
    from app.models import (ExamQuestion, PythonAnswer, PythonFile, Question,
                            Subject, SubQuestion)
    from app.services import it_bank_import

    assert Config.DB_NAME == 'itstudy', f'拒绝迁移非项目库：{Config.DB_NAME}'
    assert Config.DB_HOST.lower() in ('localhost', '127.0.0.1', '::1'), '仅允许本机数据库'

    app = create_app()
    with app.app_context():
        drafts = Question.query.filter(Question.is_builtin.is_(True),
                                       Question.background.startswith(DRAFT_PREFIX)).all()
        ids = [q.id for q in drafts]
        assert len(ids) == DRAFT_COUNT, f'草稿数量 {len(ids)} 与预期 {DRAFT_COUNT} 不符，停止'
        assert not ExamQuestion.query.filter(ExamQuestion.question_id.in_(ids)).first(), \
            '草稿已挂入试卷，停止'
        assert not PythonAnswer.query.filter(PythonAnswer.question_id.in_(ids)).first(), \
            '草稿已有学生作答，停止'

        run_dir = Path(app.instance_path) / (
            'it-bank-migration-' + datetime.now().strftime('%Y%m%d-%H%M%S'))
        run_dir.mkdir(parents=True)
        dump = run_dir / 'before-drafts.dump'
        subprocess.run(
            [_pg_dump(), '-h', Config.DB_HOST, '-p', str(Config.DB_PORT),
             '-U', Config.DB_USER, '-d', Config.DB_NAME, '--no-owner', '--no-acl',
             '--format=custom', '--file', str(dump)],
            check=True, env={**os.environ, 'PGPASSWORD': Config.DB_PASS})
        (run_dir / 'migration.txt').write_text(
            f'库：{Config.DB_NAME}@{Config.DB_HOST}:{Config.DB_PORT}\n'
            f'删除草稿：{len(ids)} 题\n备份：{dump.name}\n', encoding='utf-8')
        print('迁移前数据库备份：', dump)

        PythonFile.query.filter(PythonFile.question_id.in_(ids)).delete(synchronize_session=False)
        SubQuestion.query.filter(SubQuestion.question_id.in_(ids)).delete(synchronize_session=False)
        Question.query.filter(Question.id.in_(ids)).delete(synchronize_session=False)
        db.session.commit()
        print('已删除试导入草稿：', len(ids))

        # 旧服务曾把附件平铺复制到 static/python_files/builtin-it，正式导入不再使用
        stale = ROOT / 'static' / 'python_files' / 'builtin-it'
        if stale.is_dir():
            shutil.rmtree(stale)

        it_bank_import._run_import()
        assert it_bank_import.import_state() == 'done', it_bank_import.import_state()
        counts = it_bank_import.bank_counts()
        assert counts == dict(questions=1922, subs=392, single=1721,
                              comprehensive=75, python_fill=126), counts
        subject = Subject.query.filter_by(name='信息科技').one()
        assert subject.id in it_bank_import.granted_subject_ids(), '信息科技学科未授权'
        images = list((Path(app.static_folder) / 'question_img' / 'builtin-it').glob('*.png'))
        files = list((Path(app.config['UPLOAD_FOLDER']) / 'python_files' / 'builtin-it').rglob('*.py'))
        assert len(images) == 184 and len(files) == 126, (len(images), len(files))
        print('迁移完成：', counts, f'题图 {len(images)}，程序附件 {len(files)}')


if __name__ == '__main__':
    main()
