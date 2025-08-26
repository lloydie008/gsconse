import os
import logging
from flask import Flask, request, session, redirect, url_for, Response
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager, UserMixin, login_required
from sqlalchemy.orm import DeclarativeBase
from werkzeug.middleware.proxy_fix import ProxyFix
import json
import time

# Configure logging
logging.basicConfig(level=logging.DEBUG)

class Base(DeclarativeBase):
    pass

db = SQLAlchemy(model_class=Base)
login_manager = LoginManager()

# Import models at module level to avoid conflicts
from models import User, Division, Contestant, Category, Round, Judge, Score, AuditLog, SystemSettings

def create_app():
    app = Flask(__name__)
    app.secret_key = os.environ.get("SESSION_SECRET", "dev-secret-key-change-in-production")
    app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)

    # Database configuration
    database_url = os.environ.get("DATABASE_URL", "sqlite:///pageant.db")
    app.config["SQLALCHEMY_DATABASE_URI"] = database_url
    app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
        "pool_recycle": 300,
        "pool_pre_ping": True,
    }

    # Initialize extensions
    db.init_app(app)
    login_manager.init_app(app)
    login_manager.login_view = 'auth.login'
    login_manager.login_message = 'Please log in to access this page.'

    # Models are now imported at module level

    # Create database tables
    with app.app_context():
        db.create_all()

        # Create default admin user if none exists
        if not User.query.filter_by(username='admin').first():
            from werkzeug.security import generate_password_hash
            admin = User(
                username='admin',
                email='admin@pageant.local',
                password_hash=generate_password_hash('admin123'),
                role='admin'
            )
            db.session.add(admin)

            # Create default divisions
            male_div = Division(name='Male', description='Male contestants')
            female_div = Division(name='Female', description='Female contestants')
            db.session.add(male_div)
            db.session.add(female_div)

            db.session.commit()

            # Initialize default system settings if they don't exist
            default_settings = [
                ('pageant_name', 'Beauty Pageant Competition', 'Name of the pageant event', 'text', True),
                ('pageant_year', '2024', 'Year of the pageant', 'text', True),
                ('pageant_logo', '', 'URL to pageant logo', 'text', True),
                ('header_image', '', 'URL to header background image', 'text', True),
                ('min_score', '0', 'Minimum score allowed', 'number', False),
                ('max_score', '100', 'Maximum score allowed', 'number', False),
                ('scoring_method', 'average_score', 'Method used for calculating results', 'text', False),
                ('round_scoring', 'reset', 'How scores are handled between rounds', 'text', False),
                ('theme_mode', 'dark', 'Theme mode: light or dark', 'text', True),
                ('primary_color', '#2c3e50', 'Primary theme color', 'text', True),
                ('accent_color', '#3498db', 'Accent color for highlights', 'text', True),
            ]

            for key, value, description, setting_type, is_public in default_settings:
                if not SystemSettings.query.filter_by(key=key).first():
                    # This part assumes SystemSettings model implementation.
                    # If SystemSettings is a simple table, we'd do:
                    # new_setting = SystemSettings(key=key, value=value, ...)
                    # db.session.add(new_setting)
                    # For this example, we'll assume a helper method or direct addition that handles it.
                    try:
                        # Attempt to use a set_setting method if it exists on the model
                        # This is a placeholder, actual implementation depends on models.py
                        SystemSettings.set_setting(key, value, description, setting_type, is_public)
                    except AttributeError:
                        # Fallback if set_setting doesn't exist, assuming direct add is intended
                        # This part might need adjustment based on the actual SystemSettings model implementation
                        # For the mock SystemSettings, this path won't be taken as set_setting is defined.
                        # If using a real DB and model, ensure `set_setting` exists or adapt this.
                        pass # No operation needed if mock is used and set_setting is present.

            db.session.commit()


    # Register blueprints
    from auth import auth_bp
    from admin import admin_bp
    from judge import judge_bp

    app.register_blueprint(auth_bp, url_prefix='/auth')
    app.register_blueprint(admin_bp, url_prefix='/admin')
    app.register_blueprint(judge_bp, url_prefix='/judge')

    # User loader for Flask-Login
    @login_manager.user_loader
    def load_user(user_id):
        try:
            return User.query.get(int(user_id))
        except Exception as e:
            logging.error(f"Error loading user {user_id}: {e}")
            return None

    # Server-Sent Events for real-time updates
    @app.route('/events')
    def events():
        def event_stream():
            last_known_update = None

            while True:
                try:
                    with app.app_context():
                        # Check for round updates
                        current_update = SystemSettings.get_setting('last_round_update', '0')

                        if last_known_update is None:
                            last_known_update = current_update
                        elif current_update != last_known_update:
                            # New round update detected
                            message = SystemSettings.get_setting('round_update_message', 'A round has been updated!')
                            yield f"data: {json.dumps({'type': 'round_update', 'message': message, 'timestamp': time.time()})}\n\n"
                            last_known_update = current_update
                        else:
                            # Regular heartbeat
                            yield f"data: {json.dumps({'type': 'heartbeat', 'timestamp': time.time()})}\n\n"

                except Exception as e:
                    print(f"SSE Error: {e}")
                    yield f"data: {json.dumps({'type': 'error', 'message': str(e)})}\n\n"

                time.sleep(3)  # Check every 3 seconds

        return Response(event_stream(), mimetype='text/event-stream', headers={
            'Cache-Control': 'no-cache',
            'Connection': 'keep-alive',
            'Access-Control-Allow-Origin': '*'
        })

    # Root route redirect
    @app.route('/')
    def index():
        return redirect(url_for('auth.login'))

    @app.context_processor
    def inject_settings():
        pageant_name = SystemSettings.get_setting('pageant_name', 'Beauty Pageant Competition')
        pageant_year = SystemSettings.get_setting('pageant_year', '2024')
        pageant_logo = SystemSettings.get_setting('pageant_logo', '')
        header_image = SystemSettings.get_setting('header_image', '')
        theme_mode = SystemSettings.get_setting('theme_mode', 'dark')
        primary_color = SystemSettings.get_setting('primary_color', '#2c3e50')
        accent_color = SystemSettings.get_setting('accent_color', '#3498db')

        # Inject user theme preference from session if available
        user_theme = session.get('user_theme', theme_mode) # Default to site theme if not set

        return dict(
            pageant_name=pageant_name,
            pageant_year=pageant_year,
            pageant_logo=pageant_logo,
            header_image=header_image,
            theme_mode=theme_mode, # This is the global/default theme
            primary_color=primary_color,
            accent_color=accent_color,
            user_theme=user_theme # This is the specific user's theme preference
        )

    # Add the general theme toggle route for all authenticated users
    @app.route('/toggle-theme', methods=['POST'])
    @login_required
    def toggle_theme():
        """Toggle theme for any authenticated user"""
        if request.is_json:
            data = request.get_json()
            theme_mode = data.get('theme_mode', 'dark')
            # Store the user's preferred theme in the session
            session['user_theme'] = theme_mode
            return {'status': 'success'}
        return {'status': 'error'}


    @app.template_filter('hex_to_rgb')
    def hex_to_rgb(hex_color):
        """Convert hex color to RGB values"""
        if not hex_color:
            return "0, 0, 0"
        hex_color = hex_color.lstrip('#')
        if len(hex_color) != 6:
            return "0, 0, 0"
        try:
            r = int(hex_color[0:2], 16)
            g = int(hex_color[2:4], 16)
            b = int(hex_color[4:6], 16)
            return f"{r}, {g}, {b}"
        except ValueError:
            return "0, 0, 0"

    return app

# Create app instance
app = create_app()