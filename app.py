import os
import threading
import traceback
from datetime import datetime

from flask import Flask, request, jsonify, send_file, send_from_directory, session
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

from models import db, User, FileAsset, Comment, Job, Reply, Notification
from utils.storage import (
    ensure_dirs,
    build_file_dir,
    build_job_dir,
    allowed_csv,
    save_stream_to_path,
)
from core.repair import run_repair_job, PARAM_26_NAMES

# -----------------------------------------------------------------------------
# Flask app config
# -----------------------------------------------------------------------------
BASE_DIR = os.path.abspath(os.path.dirname(__file__))

# 可通过环境变量 DATA_DIR 覆盖，便于挂载持久化磁盘
DATA_DIR = os.environ.get('DATA_DIR', os.path.join(BASE_DIR, 'data'))
os.makedirs(DATA_DIR, exist_ok=True)

app = Flask(__name__, static_folder='static', static_url_path='/static')
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'dev-secret-change-me')

DB_PATH = os.path.join(DATA_DIR, 'app.db')
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///' + DB_PATH.replace('\\', '/')
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['MAX_CONTENT_LENGTH'] = 200 * 1024 * 1024

# SQLite + 后台线程：允许跨线程连接
app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
    'connect_args': {'check_same_thread': False}
}

# Session cookie
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['SESSION_COOKIE_SECURE'] = str(
    os.environ.get('SESSION_COOKIE_SECURE', 'false')
).lower() == 'true'
app.config['SESSION_COOKIE_HTTPONLY'] = True

db.init_app(app)
with app.app_context():
    ensure_dirs()
    db.create_all()

# -----------------------------------------------------------------------------
# Helpers: auth
# -----------------------------------------------------------------------------
def current_user():
    uid = session.get('user_id')
    if not uid:
        return None
    return db.session.get(User, uid)

def login_required(func):
    from functools import wraps
    @wraps(func)
    def wrapper(*args, **kwargs):
        if not current_user():
            return jsonify({'ok': False, 'error': '未登录'}), 401
        return func(*args, **kwargs)
    return wrapper

# 权限辅助
def can_view_file(asset: FileAsset, u: User) -> bool:
    if not asset:
        return False
    if asset.visibility == 'public':
        return True
    return u and asset.user_id == u.id

def can_comment_on_file(asset: FileAsset, u: User) -> bool:
    if not asset or not u:
        return False
    if asset.visibility == 'public':
        return True
    return asset.user_id == u.id

# -----------------------------------------------------------------------------
# Routes: basic
# -----------------------------------------------------------------------------
@app.route('/')
def index():
    return send_from_directory(app.static_folder, 'index.html')

@app.get('/health')
def health():
    return jsonify({'ok': True, 'time': datetime.utcnow().isoformat() + 'Z'})

# -----------------------------------------------------------------------------
# Routes: auth
# -----------------------------------------------------------------------------
@app.post('/api/register')
def api_register():
    data = request.get_json(silent=True) or {}
    username = (data.get('username') or '').strip()
    password = data.get('password') or ''
    if not username or not password:
        return jsonify({'ok': False, 'error': '用户名和密码不能为空'}), 400
    if len(username) > 64 or len(password) > 128:
        return jsonify({'ok': False, 'error': '用户名或密码过长'}), 400
    if db.session.query(User).filter(User.username == username).first():
        return jsonify({'ok': False, 'error': '用户名已存在'}), 400
    user = User(username=username, password_hash=generate_password_hash(password), created_at=datetime.utcnow())
    db.session.add(user)
    db.session.commit()
    session['user_id'] = user.id
    return jsonify({'ok': True, 'user': user.to_dict_public()})

@app.post('/api/login')
def api_login():
    data = request.get_json(silent=True) or {}
    username = (data.get('username') or '').strip()
    password = data.get('password') or ''
    if not username or not password:
        return jsonify({'ok': False, 'error': '用户名和密码不能为空'}), 400
    user = db.session.query(User).filter(User.username == username).first()
    if not user or not check_password_hash(user.password_hash, password):
        return jsonify({'ok': False, 'error': '用户名或密码错误'}), 400
    session['user_id'] = user.id
    return jsonify({'ok': True, 'user': user.to_dict_public()})

@app.post('/api/logout')
def api_logout():
    session.pop('user_id', None)
    return jsonify({'ok': True})

@app.get('/api/me')
def api_me():
    u = current_user()
    if not u:
        return jsonify({'ok': True, 'user': None})
    return jsonify({'ok': True, 'user': u.to_dict_public()})

# -----------------------------------------------------------------------------
# Routes: files
# -----------------------------------------------------------------------------
@app.post('/api/upload')
@login_required
def api_upload():
    u = current_user()
    kind = (request.form.get('kind') or '').strip().lower()
    visibility = (request.form.get('visibility') or 'private').strip().lower()
    note = (request.form.get('note') or '').strip()

    if kind not in {'train', 'repair', 'result'}:
        return jsonify({'ok': False, 'error': '无效的文件类型'}), 400
    if visibility not in {'private', 'public'}:
        return jsonify({'ok': False, 'error': '无效的可见性'}), 400

    if 'file' not in request.files:
        return jsonify({'ok': False, 'error': '缺少文件'}), 400
    f = request.files['file']
    if not f or f.filename == '':
        return jsonify({'ok': False, 'error': '未选择文件'}), 400

    original_name = secure_filename(f.filename)
    if not allowed_csv(original_name):
        return jsonify({'ok': False, 'error': '只允许上传 CSV 文件'}), 400

    asset = FileAsset(
        user_id=u.id, kind=kind, visibility=visibility,
        original_filename=original_name, stored_filename='',
        size=0, note=note, created_at=datetime.utcnow()
    )
    db.session.add(asset)
    db.session.commit()

    dest_dir = build_file_dir(asset)
    os.makedirs(dest_dir, exist_ok=True)
    stored_name = 'file.csv'
    dest_path = os.path.join(dest_dir, stored_name)
    save_stream_to_path(f.stream, dest_path)

    size = os.path.getsize(dest_path)
    asset.stored_filename = stored_name
    asset.size = size
    db.session.commit()

    return jsonify({'ok': True, 'file': asset.to_dict(current_user_id=u.id)})

@app.get('/api/files')
@login_required
def api_files_list():
    u = current_user()
    scope = (request.args.get('scope') or 'me').strip().lower()
    kind = (request.args.get('kind') or '').strip().lower()

    q = db.session.query(FileAsset)
    if scope == 'me':
        q = q.filter(FileAsset.user_id == u.id)
    elif scope == 'public':
        q = q.filter(FileAsset.visibility == 'public')
    else:
        return jsonify({'ok': False, 'error': '无效的 scope'}), 400

    if kind:
        if kind not in {'train', 'repair', 'result'}:
            return jsonify({'ok': False, 'error': '无效的 kind'}), 400
        q = q.filter(FileAsset.kind == kind)

    items = [f.to_dict(current_user_id=u.id) for f in q.order_by(FileAsset.created_at.desc()).all()]
    return jsonify({'ok': True, 'files': items})

@app.get('/api/file/<int:file_id>/download')
@login_required
def api_file_download(file_id: int):
    u = current_user()
    asset = db.session.get(FileAsset, file_id)
    if not asset:
        return jsonify({'ok': False, 'error': '文件不存在'}), 404
    if asset.visibility != 'public' and asset.user_id != u.id:
        return jsonify({'ok': False, 'error': '无权限下载'}), 403

    path = asset.absolute_path()
    if not os.path.exists(path):
        return jsonify({'ok': False, 'error': '文件丢失'}), 404

    as_name = asset.original_filename or f'{asset.kind}_{asset.id}.csv'
    return send_file(path, as_attachment=True, download_name=as_name)

@app.delete('/api/file/<int:file_id>')
@login_required
def api_file_delete(file_id: int):
    u = current_user()
    asset = db.session.get(FileAsset, file_id)
    if not asset:
        return jsonify({'ok': False, 'error': '文件不存在'}), 404
    if asset.user_id != u.id:
        return jsonify({'ok': False, 'error': '无权限删除'}), 403

    try:
        d = build_file_dir(asset)
        if os.path.isdir(d):
            for name in os.listdir(d):
                try:
                    os.remove(os.path.join(d, name))
                except Exception:
                    pass
            try:
                os.rmdir(d)
            except Exception:
                pass
    except Exception:
        pass

    db.session.delete(asset)
    db.session.commit()
    return jsonify({'ok': True})

# -----------------------------------------------------------------------------
# Routes: comments & replies & notifications
# -----------------------------------------------------------------------------
@app.get('/api/file/<int:file_id>/comments')
@login_required
def api_file_comments(file_id: int):
    u = current_user()
    asset = db.session.get(FileAsset, file_id)
    if not asset or not can_view_file(asset, u):
        return jsonify({'ok': False, 'error': '文件不存在或无权限查看'}), 404

    comments = db.session.query(Comment).filter(Comment.file_id == asset.id).order_by(Comment.created_at.asc()).all()
    out = []
    for c in comments:
        replies = db.session.query(Reply).filter(Reply.comment_id == c.id).order_by(Reply.created_at.asc()).all()
        out.append({
            **c.to_dict(),
            'replies': [r.to_dict() for r in replies]
        })
    return jsonify({'ok': True, 'file': asset.to_dict(current_user_id=u.id), 'comments': out})

@app.post('/api/file/<int:file_id>/comments')
@login_required
def api_file_add_comment(file_id: int):
    u = current_user()
    asset = db.session.get(FileAsset, file_id)
    if not asset:
        return jsonify({'ok': False, 'error': '文件不存在'}), 404
    if not can_comment_on_file(asset, u):
        return jsonify({'ok': False, 'error': '无权留言'}), 403

    data = request.get_json(silent=True) or {}
    content = (data.get('content') or '').strip()
    if not content:
        return jsonify({'ok': False, 'error': '内容不能为空'}), 400

    c = Comment(file_id=asset.id, user_id=u.id, content=content, created_at=datetime.utcnow())
    db.session.add(c)
    db.session.commit()

    if asset.user_id != u.id:
        notif = Notification(
            user_id=asset.user_id,
            type='comment_on_file',
            file_id=asset.id,
            comment_id=c.id,
            reply_id=None,
            content=f'{u.username} 评论了你的文件：{(content[:60]+"...") if len(content)>60 else content}',
            is_read=False,
            created_at=datetime.utcnow()
        )
        db.session.add(notif)
        db.session.commit()

    return jsonify({'ok': True, 'comment': c.to_dict()})

@app.post('/api/comment/<int:comment_id>/reply')
@login_required
def api_comment_reply(comment_id: int):
    u = current_user()
    c = db.session.get(Comment, comment_id)
    if not c:
        return jsonify({'ok': False, 'error': '评论不存在'}), 404
    asset = db.session.get(FileAsset, c.file_id)
    if not asset or not can_comment_on_file(asset, u):
        return jsonify({'ok': False, 'error': '无权回复'}), 403

    data = request.get_json(silent=True) or {}
    content = (data.get('content') or '').strip()
    if not content:
        return jsonify({'ok': False, 'error': '回复内容不能为空'}), 400

    r = Reply(comment_id=c.id, user_id=u.id, content=content, created_at=datetime.utcnow())
    db.session.add(r)
    db.session.commit()

    # 通知被回复者（非本人）
    if c.user_id != u.id:
        notif = Notification(
            user_id=c.user_id,
            type='reply_to_comment',
            file_id=asset.id,
            comment_id=c.id,
            reply_id=r.id,
            content=f'{u.username} 回复了你的留言：{(content[:60]+"...") if len(content)>60 else content}',
            is_read=False,
            created_at=datetime.utcnow()
        )
        db.session.add(notif)
        db.session.commit()

    return jsonify({'ok': True, 'reply': r.to_dict()})

# 旧接口兼容（公共文件）
@app.get('/api/public/<int:file_id>/comments')
@login_required
def api_public_comments_compat(file_id: int):
    asset = db.session.get(FileAsset, file_id)
    if not asset or asset.visibility != 'public':
        return jsonify({'ok': False, 'error': '公共文件不存在'}), 404
    return api_file_comments(file_id)

@app.post('/api/public/<int:file_id>/comments')
@login_required
def api_public_add_comment_compat(file_id: int):
    asset = db.session.get(FileAsset, file_id)
    if not asset or asset.visibility != 'public':
        return jsonify({'ok': False, 'error': '公共文件不存在'}), 404
    return api_file_add_comment(file_id)

# 通知
@app.get('/api/notifications')
@login_required
def api_notifications():
    u = current_user()
    q = db.session.query(Notification).filter(Notification.user_id == u.id).order_by(Notification.is_read.asc(), Notification.created_at.desc())
    items = [n.to_dict() for n in q.all()]
    return jsonify({'ok': True, 'notifications': items})

@app.post('/api/notifications/mark-read')
@login_required
def api_notifications_mark_read():
    u = current_user()
    data = request.get_json(silent=True) or {}
    ids = data.get('ids') or []
    mark_all = bool(data.get('all'))
    q = db.session.query(Notification).filter(Notification.user_id == u.id)
    if not mark_all and ids:
        q = q.filter(Notification.id.in_(ids))
    for n in q.all():
        n.is_read = True
    db.session.commit()
    return jsonify({'ok': True})

# -----------------------------------------------------------------------------
# Routes: single-row generator
# -----------------------------------------------------------------------------
@app.post('/api/generate-single-row')
@login_required
def api_generate_single_row():
    u = current_user()
    data = request.get_json(silent=True) or {}
    row_vals = []
    for name in PARAM_26_NAMES:
        v = data.get(name)
        row_vals.append('' if v is None else str(v))

    asset = FileAsset(
        user_id=u.id,
        kind='repair',
        visibility='private',
        original_filename=f'single_row_{datetime.utcnow().strftime("%Y%m%d_%H%M%S")}.csv',
        stored_filename='',
        size=0,
        note='由单行参数输入自动生成',
        created_at=datetime.utcnow()
    )
    db.session.add(asset)
    db.session.commit()

    dest_dir = build_file_dir(asset)
    os.makedirs(dest_dir, exist_ok=True)
    path = os.path.join(dest_dir, 'file.csv')
    with open(path, 'w', encoding='utf-8') as f:
        f.write(','.join(row_vals) + '\n')
    asset.stored_filename = 'file.csv'
    asset.size = os.path.getsize(path)
    db.session.commit()

    return jsonify({'ok': True, 'file': asset.to_dict(current_user_id=u.id)})

# -----------------------------------------------------------------------------
# Routes: run repair job
# -----------------------------------------------------------------------------
def _job_runner(job_id: int):
    # 在后台线程里打开 app context，确保 db 可用
    with app.app_context():
        job = db.session.get(Job, job_id)
        if not job:
            return
        try:
            job.status = 'running'
            job.progress = 0.05
            job.message = '开始执行'
            job.updated_at = datetime.utcnow()
            db.session.commit()

            train_asset = db.session.get(FileAsset, job.train_file_id)
            repair_asset = db.session.get(FileAsset, job.repair_file_id)
            if not train_asset or not repair_asset:
                raise RuntimeError('训练集或修复集文件不存在')

            if train_asset.visibility != 'public' and train_asset.user_id != job.user_id:
                raise RuntimeError('无权使用该训练集')
            if repair_asset.visibility != 'public' and repair_asset.user_id != job.user_id:
                raise RuntimeError('无权使用该修复集')

            train_path = train_asset.absolute_path()
            repair_path = repair_asset.absolute_path()
            if not os.path.exists(train_path) or not os.path.exists(repair_path):
                raise RuntimeError('文件丢失')

            job_dir = build_job_dir(job)
            os.makedirs(job_dir, exist_ok=True)

            def progress_cb(p: float, msg: str = ''):
                j = db.session.get(Job, job_id)
                if not j:
                    return
                j.progress = max(0.0, min(1.0, float(p)))
                if msg:
                    j.message = msg
                j.updated_at = datetime.utcnow()
                db.session.commit()

            result_csv, _ = run_repair_job(
                train_csv_path=train_path,
                repair_csv_path=repair_path,
                out_dir=job_dir,
                progress_callback=progress_cb
            )

            result_asset = FileAsset(
                user_id=job.user_id,
                kind='result',
                visibility='private',
                original_filename=os.path.basename(result_csv),
                stored_filename='file.csv',
                size=0,
                note=f'作业 {job.id} 结果',
                created_at=datetime.utcnow()
            )
            db.session.add(result_asset)
            db.session.commit()

            result_dir = build_file_dir(result_asset)
            os.makedirs(result_dir, exist_ok=True)
            dest_result = os.path.join(result_dir, 'file.csv')
            with open(result_csv, 'rb') as rf, open(dest_result, 'wb') as wf:
                while True:
                    chunk = rf.read(1024 * 1024)
                    if not chunk:
                        break
                    wf.write(chunk)
            result_asset.size = os.path.getsize(dest_result)
            db.session.commit()

            job.result_file_id = result_asset.id
            job.status = 'done'
            job.progress = 1.0
            job.message = '完成'
            job.updated_at = datetime.utcnow()
            db.session.commit()

        except Exception as e:
            job = db.session.get(Job, job_id)
            if job:
                job.status = 'error'
                job.message = f'失败: {str(e)}'
                job.progress = 1.0
                job.updated_at = datetime.utcnow()
                db.session.commit()
            traceback.print_exc()

@app.post('/api/run-job')
@login_required
def api_run_job():
    u = current_user()
    data = request.get_json(silent=True) or {}
    train_file_id = data.get('train_file_id')
    repair_file_id = data.get('repair_file_id')
    if not train_file_id or not repair_file_id:
        return jsonify({'ok': False, 'error': '缺少文件选择'}), 400

    job = Job(
        user_id=u.id,
        train_file_id=int(train_file_id),
        repair_file_id=int(repair_file_id),
        status='queued',
        progress=0.0,
        message='排队中',
        result_file_id=None,
        created_at=datetime.utcnow(),
        updated_at=datetime.utcnow()
    )
    db.session.add(job)
    db.session.commit()

    t = threading.Thread(target=_job_runner, args=(job.id,))
    t.daemon = True
    t.start()

    return jsonify({'ok': True, 'job': job.to_dict()})

@app.get('/api/job/<int:job_id>')
@login_required
def api_job_status(job_id: int):
    u = current_user()
    job = db.session.get(Job, job_id)
    if not job or job.user_id != u.id:
        return jsonify({'ok': False, 'error': '作业不存在'}), 404
    return jsonify({'ok': True, 'job': job.to_dict()})

# -----------------------------------------------------------------------------
# Main
# -----------------------------------------------------------------------------
if __name__ == '__main__':
    # 本地调试：如需外网访问可改 0.0.0.0；托管平台用 gunicorn 启动
    app.run(host='127.0.0.1', port=5000, debug=False)
