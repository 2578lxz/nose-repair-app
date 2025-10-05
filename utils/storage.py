import os

# 以项目根为默认 data 目录；可通过环境变量 DATA_DIR 覆盖
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.environ.get('DATA_DIR', os.path.join(_PROJECT_ROOT, 'data'))

UPLOAD_ROOT = os.path.join(DATA_DIR, 'uploads')
JOB_ROOT = os.path.join(DATA_DIR, 'jobs')

file_kind_choices = {'train', 'repair', 'result'}
file_visibility_choices = {'private', 'public'}

def ensure_dirs():
    os.makedirs(UPLOAD_ROOT, exist_ok=True)
    os.makedirs(JOB_ROOT, exist_ok=True)
    for k in file_kind_choices:
        os.makedirs(os.path.join(UPLOAD_ROOT, k), exist_ok=True)

def allowed_csv(filename: str) -> bool:
    filename = filename or ''
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in {'csv'}

def build_file_dir(asset) -> str:
    return os.path.join(UPLOAD_ROOT, asset.kind, str(asset.id))

def build_job_dir(job) -> str:
    return os.path.join(JOB_ROOT, str(job.id))

def save_stream_to_path(stream, dest_path: str):
    os.makedirs(os.path.dirname(dest_path), exist_ok=True)
    with open(dest_path, 'wb') as f:
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            f.write(chunk)
