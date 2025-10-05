import os
from datetime import datetime
from typing import Optional
from flask_sqlalchemy import SQLAlchemy
from utils.storage import UPLOAD_ROOT, JOB_ROOT  # 统一根路径

db = SQLAlchemy()

class User(db.Model):
    __tablename__ = 'users'
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(64), unique=True, nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    def to_dict_public(self):
        return {
            'id': self.id,
            'username': self.username,
            'created_at': self.created_at.isoformat() + 'Z'
        }

class FileAsset(db.Model):
    __tablename__ = 'files'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    kind = db.Column(db.String(16), nullable=False)  # train | repair | result
    visibility = db.Column(db.String(16), nullable=False, default='private')  # private | public
    original_filename = db.Column(db.String(255), nullable=False)
    stored_filename = db.Column(db.String(255), nullable=False)
    size = db.Column(db.Integer, nullable=False, default=0)
    note = db.Column(db.String(500), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    user = db.relationship('User', backref=db.backref('files', lazy=True))

    def base_dir(self):
        # 使用 storage 的根路径，保证与挂载卷一致
        return os.path.join(UPLOAD_ROOT, self.kind, str(self.id))

    def absolute_path(self):
        return os.path.join(self.base_dir(), self.stored_filename or 'file.csv')

    def to_dict(self, current_user_id: Optional[int] = None):
        return {
            'id': self.id,
            'user_id': self.user_id,
            'owner': self.user.username if self.user else None,
            'kind': self.kind,
            'visibility': self.visibility,
            'original_filename': self.original_filename,
            'size': self.size,
            'note': self.note or '',
            'created_at': self.created_at.isoformat() + 'Z',
            'can_delete': current_user_id is not None and current_user_id == self.user_id
        }

class Comment(db.Model):
    __tablename__ = 'comments'
    id = db.Column(db.Integer, primary_key=True)
    file_id = db.Column(db.Integer, db.ForeignKey('files.id'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    content = db.Column(db.String(2000), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    file = db.relationship('FileAsset', backref=db.backref('comments', lazy=True))
    user = db.relationship('User', backref=db.backref('comments', lazy=True))

    def to_dict(self):
        return {
            'id': self.id,
            'file_id': self.file_id,
            'user_id': self.user_id,
            'user': self.user.username if self.user else None,
            'content': self.content,
            'created_at': self.created_at.isoformat() + 'Z'
        }

class Reply(db.Model):
    __tablename__ = 'replies'
    id = db.Column(db.Integer, primary_key=True)
    comment_id = db.Column(db.Integer, db.ForeignKey('comments.id'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    content = db.Column(db.String(2000), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    comment = db.relationship('Comment', backref=db.backref('replies', lazy=True))
    user = db.relationship('User', backref=db.backref('replies', lazy=True))

    def to_dict(self):
        return {
            'id': self.id,
            'comment_id': self.comment_id,
            'user_id': self.user_id,
            'user': self.user.username if self.user else None,
            'content': self.content,
            'created_at': self.created_at.isoformat() + 'Z'
        }

class Notification(db.Model):
    __tablename__ = 'notifications'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    type = db.Column(db.String(32), nullable=False)  # comment_on_file | reply_to_comment
    file_id = db.Column(db.Integer, db.ForeignKey('files.id'), nullable=True)
    comment_id = db.Column(db.Integer, db.ForeignKey('comments.id'), nullable=True)
    reply_id = db.Column(db.Integer, db.ForeignKey('replies.id'), nullable=True)
    content = db.Column(db.String(500), nullable=True)
    is_read = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    user = db.relationship('User', backref=db.backref('notifications', lazy=True))

    def to_dict(self):
        return {
            'id': self.id,
            'user_id': self.user_id,
            'type': self.type,
            'file_id': self.file_id,
            'comment_id': self.comment_id,
            'reply_id': self.reply_id,
            'content': self.content or '',
            'is_read': bool(self.is_read),
            'created_at': self.created_at.isoformat() + 'Z'
        }

class Job(db.Model):
    __tablename__ = 'jobs'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    train_file_id = db.Column(db.Integer, db.ForeignKey('files.id'), nullable=False)
    repair_file_id = db.Column(db.Integer, db.ForeignKey('files.id'), nullable=False)
    status = db.Column(db.String(16), nullable=False, default='queued')  # queued|running|done|error
    progress = db.Column(db.Float, nullable=False, default=0.0)
    message = db.Column(db.String(500), nullable=True)
    result_file_id = db.Column(db.Integer, db.ForeignKey('files.id'), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    user = db.relationship('User', backref=db.backref('jobs', lazy=True))

    def job_dir(self):
        return os.path.join(JOB_ROOT, str(self.id))

    def to_dict(self):
        return {
            'id': self.id,
            'user_id': self.user_id,
            'train_file_id': self.train_file_id,
            'repair_file_id': self.repair_file_id,
            'status': self.status,
            'progress': self.progress,
            'message': self.message or '',
            'result_file_id': self.result_file_id,
            'created_at': self.created_at.isoformat() + 'Z',
            'updated_at': self.updated_at.isoformat() + 'Z'
        }
