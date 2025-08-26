from app import db
from flask_login import UserMixin
from datetime import datetime
from sqlalchemy import CheckConstraint

class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(64), unique=True, nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    role = db.Column(db.String(20), nullable=False, default='judge')  # 'admin' or 'judge'
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    # Relationship for judge scores
    scores = db.relationship('Score', backref='judge_user', lazy=True)
    
    @property
    def is_judge(self):
        """Check if user is a judge"""
        return self.role == 'judge' and self.is_active

class Division(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(50), unique=True, nullable=False)
    description = db.Column(db.Text)
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    # Relationships
    contestants = db.relationship('Contestant', backref='division', lazy=True)

class Contestant(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    number = db.Column(db.Integer, nullable=False)  # Contestant number within division
    name = db.Column(db.String(100), nullable=False)
    division_id = db.Column(db.Integer, db.ForeignKey('division.id'), nullable=False)
    photo_url = db.Column(db.String(255))  # Optional photo
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    # Relationships
    scores = db.relationship('Score', backref='contestant', lazy=True)
    round_participations = db.relationship('RoundParticipation', backref='contestant', lazy=True)
    
    # Ensure unique contestant number per division
    __table_args__ = (
        db.UniqueConstraint('number', 'division_id', name='unique_contestant_number_per_division'),
    )

class Category(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    description = db.Column(db.Text)
    weight = db.Column(db.Float, nullable=False, default=1.0)  # Percentage weight (0.0-1.0)
    criteria = db.Column(db.Text)  # JSON string of criteria with weights
    order = db.Column(db.Integer, default=0)
    min_score = db.Column(db.Float, nullable=True)  # Category-specific minimum score (overrides default)
    max_score = db.Column(db.Float, nullable=True)  # Category-specific maximum score (overrides default)
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    # Relationships
    scores = db.relationship('Score', backref='category', lazy=True)
    round_categories = db.relationship('RoundCategory', backref='category', lazy=True)
    
    def get_min_score(self):
        """Get the minimum score for this category (category-specific or default)"""
        if self.min_score is not None:
            return self.min_score
        from models import SystemSettings
        return SystemSettings.get_setting('min_score', 0)
    
    def get_max_score(self):
        """Get the maximum score for this category (category-specific or default)"""
        if self.max_score is not None:
            return self.max_score
        from models import SystemSettings
        return SystemSettings.get_setting('max_score', 100)

class Round(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    description = db.Column(db.Text)
    round_number = db.Column(db.Integer, nullable=False)
    top_n_advance = db.Column(db.Integer)  # Number of contestants to advance
    is_active = db.Column(db.Boolean, default=False)
    is_locked = db.Column(db.Boolean, default=False)
    is_completed = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    # Relationships
    round_categories = db.relationship('RoundCategory', backref='round', lazy=True)
    round_participations = db.relationship('RoundParticipation', backref='round', lazy=True)

class RoundCategory(db.Model):
    """Junction table for rounds and categories with activation status"""
    id = db.Column(db.Integer, primary_key=True)
    round_id = db.Column(db.Integer, db.ForeignKey('round.id'), nullable=False)
    category_id = db.Column(db.Integer, db.ForeignKey('category.id'), nullable=False)
    is_active = db.Column(db.Boolean, default=True)
    is_locked = db.Column(db.Boolean, default=False)
    
    # Relationships
    scores = db.relationship('Score', backref='round_category', lazy=True)
    
    # Ensure unique round-category combination
    __table_args__ = (
        db.UniqueConstraint('round_id', 'category_id', name='unique_round_category'),
    )

class RoundParticipation(db.Model):
    """Track which contestants participate in which rounds"""
    id = db.Column(db.Integer, primary_key=True)
    round_id = db.Column(db.Integer, db.ForeignKey('round.id'), nullable=False)
    contestant_id = db.Column(db.Integer, db.ForeignKey('contestant.id'), nullable=False)
    advanced_from_previous = db.Column(db.Boolean, default=True)
    total_score = db.Column(db.Float, default=0.0)
    rank = db.Column(db.Integer)
    
    # Ensure unique round-contestant combination
    __table_args__ = (
        db.UniqueConstraint('round_id', 'contestant_id', name='unique_round_contestant'),
    )

class Judge(db.Model):
    """Extended judge information linked to User"""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    judge_number = db.Column(db.Integer, unique=True, nullable=False)
    first_name = db.Column(db.String(50), nullable=False)
    last_name = db.Column(db.String(50), nullable=False)
    credentials = db.Column(db.Text)
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    # Relationships
    user = db.relationship('User', backref='judge_profile')

class Score(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    judge_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    contestant_id = db.Column(db.Integer, db.ForeignKey('contestant.id'), nullable=False)
    category_id = db.Column(db.Integer, db.ForeignKey('category.id'), nullable=False)
    round_category_id = db.Column(db.Integer, db.ForeignKey('round_category.id'), nullable=False)
    raw_score = db.Column(db.Float, nullable=False)  # Raw score from judge
    weighted_score = db.Column(db.Float, nullable=False)  # Score after applying weights
    criteria_scores = db.Column(db.Text)  # JSON string of individual criteria scores
    is_submitted = db.Column(db.Boolean, default=False)
    submitted_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Constraint to ensure score is within valid range
    __table_args__ = (
        CheckConstraint('raw_score >= 0 AND raw_score <= 100', name='valid_score_range'),
        db.UniqueConstraint('judge_id', 'contestant_id', 'round_category_id', name='unique_judge_contestant_round_category_score'),
    )

class AuditLog(db.Model):
    """Track important system changes and overrides"""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    action = db.Column(db.String(100), nullable=False)
    table_name = db.Column(db.String(50))
    record_id = db.Column(db.Integer)
    old_values = db.Column(db.Text)  # JSON string
    new_values = db.Column(db.Text)  # JSON string
    reason = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    # Relationships
    user = db.relationship('User', backref='audit_logs')



class SystemSettings(db.Model):
    """System-wide configuration settings"""
    id = db.Column(db.Integer, primary_key=True)
    key = db.Column(db.String(100), unique=True, nullable=False)
    value = db.Column(db.Text)
    description = db.Column(db.Text)
    setting_type = db.Column(db.String(20), default='text')  # text, number, boolean, json
    is_public = db.Column(db.Boolean, default=False)  # Can be accessed by non-admin users
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    @staticmethod
    def get_setting(key, default=None):
        """Get a setting value by key"""
        setting = SystemSettings.query.filter_by(key=key).first()
        if setting:
            if setting.setting_type == 'boolean':
                return setting.value.lower() in ('true', '1', 'yes')
            elif setting.setting_type == 'number':
                try:
                    return float(setting.value) if '.' in setting.value else int(setting.value)
                except (ValueError, TypeError):
                    return default
            elif setting.setting_type == 'json':
                try:
                    import json
                    return json.loads(setting.value)
                except (ValueError, TypeError):
                    return default
            return setting.value
        return default

    @staticmethod
    def set_setting(key, value, description=None, setting_type='text', is_public=False):
        """Set a setting value"""
        setting = SystemSettings.query.filter_by(key=key).first()
        if setting:
            setting.value = str(value)
            setting.updated_at = datetime.utcnow()
            if description:
                setting.description = description
        else:
            setting = SystemSettings(
                key=key,
                value=str(value),
                description=description,
                setting_type=setting_type,
                is_public=is_public
            )
            db.session.add(setting)
        db.session.commit()
        return setting
