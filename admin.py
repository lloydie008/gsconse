import csv
import io
import json
import tempfile
import zipfile
from datetime import datetime
from werkzeug.utils import secure_filename


from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify, make_response
from flask_login import login_required, current_user
from functools import wraps
from app import db
from models import User, Division, Contestant, Category, Round, RoundCategory, RoundParticipation, Judge, Score, AuditLog, SystemSettings
from werkzeug.security import generate_password_hash
from utils import export_to_pdf, export_to_csv, calculate_round_results, advance_contestants
import json
from datetime import datetime

def log_audit(user_id, action, table_name, record_id, reason=None, old_values=None, new_values=None):
    """Log audit trail for important system changes"""
    try:
        from models import AuditLog
        audit_log = AuditLog(
            user_id=user_id,
            action=action,
            table_name=table_name,
            record_id=record_id,
            old_values=json.dumps(old_values) if old_values else None,
            new_values=json.dumps(new_values) if new_values else None,
            reason=reason
        )
        db.session.add(audit_log)
        db.session.commit()
    except Exception as e:
        print(f"Audit log error: {e}")
        # Don't fail the main operation if audit logging fails

admin_bp = Blueprint('admin', __name__)

def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated or current_user.role != 'admin':
            flash('Admin access required.', 'error')
            return redirect(url_for('auth.login'))
        return f(*args, **kwargs)
    return decorated_function

@admin_bp.route('/dashboard')
@login_required
@admin_required
def dashboard():
    # Get statistics
    total_contestants = Contestant.query.filter_by(is_active=True).count()
    total_judges = User.query.filter_by(role='judge', is_active=True).count()
    active_rounds = Round.query.filter_by(is_active=True).count()

    # Get recent scoring activity (last 10 scores)
    recent_scores = Score.query.filter_by(is_submitted=True).order_by(Score.submitted_at.desc()).limit(10).all()

    # Get judges with finalization status
    judges = User.query.filter_by(role='judge', is_active=True).all()
    finalized_judges_setting = SystemSettings.get_setting('finalized_judges', '[]')
    import json
    try:
        finalized_judges = json.loads(finalized_judges_setting)
    except:
        finalized_judges = []

    # Get pageant settings
    pageant_name = SystemSettings.get_setting('pageant_name', 'Beauty Pageant Competition')
    pageant_year = SystemSettings.get_setting('pageant_year', '2024')
    pageant_logo = SystemSettings.get_setting('pageant_logo', '')
    header_image = SystemSettings.get_setting('header_image', '')

    return render_template('admin/dashboard.html',
                         total_contestants=total_contestants,
                         total_judges=total_judges,
                         active_rounds=active_rounds,
                         recent_scores=recent_scores,
                         judges=judges,
                         finalized_judges=finalized_judges,
                         pageant_name=pageant_name,
                         pageant_year=pageant_year,
                         pageant_logo=pageant_logo,
                         header_image=header_image)

@admin_bp.route('/divisions')
@login_required
@admin_required
def divisions():
    divisions = Division.query.order_by(Division.name).all()
    return render_template('admin/divisions.html', divisions=divisions)

@admin_bp.route('/divisions/create', methods=['POST'])
@login_required
@admin_required
def create_division():
    name = request.form.get('name')
    description = request.form.get('description', '')

    if not name:
        flash('Division name is required.', 'error')
        return redirect(url_for('admin.divisions'))

    # Check if division already exists
    if Division.query.filter_by(name=name).first():
        flash('Division with this name already exists.', 'error')
        return redirect(url_for('admin.divisions'))

    division = Division(name=name, description=description)
    db.session.add(division)
    db.session.commit()

    flash(f'Division "{name}" created successfully.', 'success')
    return redirect(url_for('admin.divisions'))

@admin_bp.route('/contestants')
@login_required
@admin_required
def contestants():
    division_id = request.args.get('division_id', type=int)
    divisions = Division.query.filter_by(is_active=True).order_by(Division.name).all()

    if division_id:
        contestants = Contestant.query.filter_by(division_id=division_id, is_active=True).order_by(Contestant.number).all()
        selected_division = Division.query.get(division_id)
    else:
        contestants = Contestant.query.filter_by(is_active=True).order_by(Contestant.division_id, Contestant.number).all()
        selected_division = None

    return render_template('admin/contestants.html',
                         contestants=contestants,
                         divisions=divisions,
                         selected_division=selected_division)

@admin_bp.route('/contestants/create', methods=['POST'])
@login_required
@admin_required
def create_contestant():
    name = request.form.get('name')
    division_id = request.form.get('division_id', type=int)
    photo_url = request.form.get('photo_url', '')

    if not name or not division_id:
        flash('Name and division are required.', 'error')
        return redirect(url_for('admin.contestants'))

    # Get next contestant number for this division
    last_contestant = Contestant.query.filter_by(division_id=division_id).order_by(Contestant.number.desc()).first()
    next_number = (last_contestant.number + 1) if last_contestant else 1

    contestant = Contestant(
        name=name,
        division_id=division_id,
        number=next_number,
        photo_url=photo_url if photo_url else None
    )

    db.session.add(contestant)
    db.session.commit()

    flash(f'Contestant "{name}" added as #{next_number}.', 'success')
    return redirect(url_for('admin.contestants', division_id=division_id))

@admin_bp.route('/categories')
@login_required
@admin_required
def categories():
    categories = Category.query.filter_by(is_active=True).order_by(Category.order, Category.name).all()
    return render_template('admin/categories.html', categories=categories)

@admin_bp.route('/categories/create', methods=['POST'])
@login_required
@admin_required
def create_category():
    name = request.form.get('name')
    description = request.form.get('description', '')
    weight = request.form.get('weight', 1.0, type=float)
    criteria = request.form.get('criteria', '')
    min_score = request.form.get('min_score', type=float) if request.form.get('min_score') else None
    max_score = request.form.get('max_score', type=float) if request.form.get('max_score') else None

    if not name:
        flash('Category name is required.', 'error')
        return redirect(url_for('admin.categories'))

    # Validate score range if both are provided
    if min_score is not None and max_score is not None and min_score >= max_score:
        flash('Minimum score must be less than maximum score.', 'error')
        return redirect(url_for('admin.categories'))

    # Get next order number
    last_category = Category.query.order_by(Category.order.desc()).first()
    next_order = (last_category.order + 1) if last_category else 1

    category = Category(
        name=name,
        description=description,
        weight=weight / 100.0,  # Convert percentage to decimal
        criteria=criteria,
        order=next_order,
        min_score=min_score,
        max_score=max_score
    )

    db.session.add(category)
    db.session.commit()

    flash(f'Category "{name}" created successfully.', 'success')
    return redirect(url_for('admin.categories'))

@admin_bp.route('/rounds')
@login_required
@admin_required
def rounds():
    rounds = Round.query.order_by(Round.round_number).all()
    categories = Category.query.filter_by(is_active=True).order_by(Category.order).all()
    return render_template('admin/rounds.html', rounds=rounds, categories=categories)

@admin_bp.route('/rounds/create', methods=['POST'])
@login_required
@admin_required
def create_round():
    name = request.form.get('name')
    description = request.form.get('description', '')
    top_n_advance = request.form.get('top_n_advance', type=int)
    category_ids = request.form.getlist('category_ids', type=int)

    if not name:
        flash('Round name is required.', 'error')
        return redirect(url_for('admin.rounds'))

    # Get next round number
    last_round = Round.query.order_by(Round.round_number.desc()).first()
    next_number = (last_round.round_number + 1) if last_round else 1

    round_obj = Round(
        name=name,
        description=description,
        round_number=next_number,
        top_n_advance=top_n_advance
    )

    db.session.add(round_obj)
    db.session.commit()

    # Add categories to round
    for category_id in category_ids:
        round_category = RoundCategory(round_id=round_obj.id, category_id=category_id)
        db.session.add(round_category)

    db.session.commit()

    flash(f'Round "{name}" created successfully.', 'success')
    return redirect(url_for('admin.rounds'))

@admin_bp.route('/rounds/<int:round_id>/activate', methods=['POST'])
@login_required
@admin_required
def activate_round(round_id):
    round_obj = Round.query.get_or_404(round_id)
    round_obj.is_active = True

    # Add all active contestants to this round if it's the first round
    if round_obj.round_number == 1:
        contestants = Contestant.query.filter_by(is_active=True).all()
        for contestant in contestants:
            participation = RoundParticipation(
                round_id=round_obj.id,
                contestant_id=contestant.id,
                advanced_from_previous=True
            )
            db.session.add(participation)

    # Notify judges of round activation
    from datetime import datetime
    import time
    SystemSettings.set_setting('last_round_update', str(time.time()), 'Last round activation timestamp', 'text', False)
    SystemSettings.set_setting('round_update_message', f'Round "{round_obj.name}" has been activated and is now available for scoring!', 'Latest round update message', 'text', False)

    db.session.commit()

    # Log the activation
    log_audit(
        user_id=current_user.id,
        action='activate_round',
        table_name='round',
        record_id=round_obj.id,
        reason=f'Round "{round_obj.name}" activated by {current_user.username}'
    )

    flash(f'Round "{round_obj.name}" activated successfully.', 'success')
    return redirect(url_for('admin.rounds'))

@admin_bp.route('/rounds/<int:round_id>/lock', methods=['POST'])
@login_required
@admin_required
def lock_round(round_id):
    round_obj = Round.query.get_or_404(round_id)
    round_obj.is_locked = True

    # Lock all round categories
    for round_category in round_obj.round_categories:
        round_category.is_locked = True

    # Notify judges of round lock
    import time
    SystemSettings.set_setting('last_round_update', str(time.time()), 'Last round update timestamp', 'text', False)
    SystemSettings.set_setting('round_update_message', f'Round "{round_obj.name}" has been locked. No more scoring allowed for this round.', 'Latest round update message', 'text', False)

    db.session.commit()

    # Log the lock
    log_audit(
        user_id=current_user.id,
        action='lock_round',
        table_name='round',
        record_id=round_obj.id,
        reason=f'Round "{round_obj.name}" locked by {current_user.username}'
    )

    flash(f'Round "{round_obj.name}" locked successfully.', 'success')
    return redirect(url_for('admin.rounds'))

@admin_bp.route('/rounds/<int:round_id>/complete', methods=['POST'])
@login_required
@admin_required
def complete_round(round_id):
    round_obj = Round.query.get_or_404(round_id)

    # Calculate results
    calculate_round_results(round_id)

    # Advance contestants if specified
    if round_obj.top_n_advance:
        advance_contestants(round_id, round_obj.top_n_advance)

    round_obj.is_completed = True
    round_obj.is_locked = True

    # Notify judges of round completion
    import time
    SystemSettings.set_setting('last_round_update', str(time.time()), 'Last round update timestamp', 'text', False)
    SystemSettings.set_setting('round_update_message', f'Round "{round_obj.name}" has been completed! Results are now being calculated.', 'Latest round update message', 'text', False)

    db.session.commit()

    # Log the completion
    log_audit(
        user_id=current_user.id,
        action='complete_round',
        table_name='round',
        record_id=round_obj.id,
        reason=f'Round "{round_obj.name}" completed by {current_user.username}'
    )

    flash(f'Round "{round_obj.name}" completed successfully.', 'success')
    return redirect(url_for('admin.rounds'))

@admin_bp.route('/rounds/<int:round_id>/edit', methods=['POST'])
@login_required
@admin_required
def edit_round(round_id):
    round_obj = Round.query.get_or_404(round_id)

    # Don't allow editing of active or completed rounds
    if round_obj.is_active or round_obj.is_completed:
        flash('Cannot edit active or completed rounds.', 'error')
        return redirect(url_for('admin.rounds'))

    name = request.form.get('name')
    description = request.form.get('description', '')
    top_n_advance = request.form.get('top_n_advance', type=int)
    category_ids = request.form.getlist('category_ids', type=int)

    if not name:
        flash('Round name is required.', 'error')
        return redirect(url_for('admin.rounds'))

    round_obj.name = name
    round_obj.description = description
    round_obj.top_n_advance = top_n_advance

    # Update round categories
    # Remove existing round categories
    RoundCategory.query.filter_by(round_id=round_id).delete()

    # Add new categories
    for category_id in category_ids:
        round_category = RoundCategory(round_id=round_obj.id, category_id=category_id)
        db.session.add(round_category)

    db.session.commit()
    flash(f'Round "{name}" updated successfully.', 'success')
    return redirect(url_for('admin.rounds'))

@admin_bp.route('/rounds/<int:round_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_round(round_id):
    round_obj = Round.query.get_or_404(round_id)

    # Don't allow deletion of rounds with scores
    has_scores = Score.query.join(RoundCategory).filter(RoundCategory.round_id == round_id).first()
    if has_scores:
        flash('Cannot delete round that has submitted scores.', 'error')
        return redirect(url_for('admin.rounds'))

    # Delete round categories first
    RoundCategory.query.filter_by(round_id=round_id).delete()

    # Delete round participations
    RoundParticipation.query.filter_by(round_id=round_id).delete()

    # Delete the round
    db.session.delete(round_obj)
    db.session.commit()

    flash(f'Round "{round_obj.name}" deleted successfully.', 'success')
    return redirect(url_for('admin.rounds'))

@admin_bp.route('/judges')
@login_required
@admin_required
def judges():
    judges = User.query.filter_by(role='judge').order_by(User.username).all()
    return render_template('admin/judges.html', judges=judges)

@admin_bp.route('/judges/create', methods=['POST'])
@login_required
@admin_required
def create_judge():
    username = request.form.get('username')
    email = request.form.get('email')
    password = request.form.get('password')
    first_name = request.form.get('first_name', '')
    last_name = request.form.get('last_name', '')

    if not username or not email or not password:
        flash('Username, email, and password are required.', 'error')
        return redirect(url_for('admin.judges'))

    # Check if user already exists
    if User.query.filter_by(username=username).first():
        flash('Username already exists.', 'error')
        return redirect(url_for('admin.judges'))

    if User.query.filter_by(email=email).first():
        flash('Email already exists.', 'error')
        return redirect(url_for('admin.judges'))

    user = User(
        username=username,
        email=email,
        password_hash=generate_password_hash(password),
        role='judge'
    )

    db.session.add(user)
    db.session.flush()  # Get the user ID

    # Create judge profile and assign judge number
    if first_name or last_name:
        # Find the next available judge number (reuse deleted numbers)
        existing_numbers = [j.judge_number for j in Judge.query.all() if j.judge_number is not None]
        next_judge_number = 1
        while next_judge_number in existing_numbers:
            next_judge_number += 1

        judge_profile = Judge(
            user_id=user.id,
            judge_number=next_judge_number,
            first_name=first_name,
            last_name=last_name
        )
        db.session.add(judge_profile)
        flash(f'Judge "{username}" created successfully with judge number #{next_judge_number}.', 'success')
    else:
        # Even if no name provided, create profile with judge number
        existing_numbers = [j.judge_number for j in Judge.query.all() if j.judge_number is not None]
        next_judge_number = 1
        while next_judge_number in existing_numbers:
            next_judge_number += 1

        judge_profile = Judge(
            user_id=user.id,
            judge_number=next_judge_number,
            first_name=first_name or '',
            last_name=last_name or ''
        )
        db.session.add(judge_profile)
        flash(f'Judge "{username}" created successfully with judge number #{next_judge_number}.', 'success')

    db.session.commit()
    return redirect(url_for('admin.judges'))

@admin_bp.route('/results')
@login_required
@admin_required
def results():
    round_id = request.args.get('round_id', type=int)
    division_id = request.args.get('division_id', type=int)
    category_id = request.args.get('category_id', type=int)

    rounds = Round.query.order_by(Round.round_number).all()
    divisions = Division.query.filter_by(is_active=True).order_by(Division.name).all()
    all_categories = Category.query.filter_by(is_active=True).order_by(Category.order).all()

    results = []
    overall_winners = []
    division_rankings = {}
    category_division_rankings = {}
    category_winners = {}

    # Get list of disabled judge IDs from SystemSettings
    disabled_judges_setting = SystemSettings.get_setting('disabled_judges', '[]')
    try:
        excluded_judge_ids = json.loads(disabled_judges_setting)
    except:
        excluded_judge_ids = []

    if round_id:
        selected_round = Round.query.get(round_id)

        # Get overall results for the round
        participations = RoundParticipation.query.filter_by(round_id=round_id).join(Contestant).order_by(RoundParticipation.rank).all()

        if division_id:
            participations = [p for p in participations if p.contestant.division_id == division_id]

        results = participations

        # Calculate overall winners (top 3 across all divisions)
        if participations:
            overall_winners = participations[:3]

        # Calculate division rankings (ranking within each division)
        all_participations = RoundParticipation.query.filter_by(round_id=round_id).join(Contestant).all()

        # Recalculate total scores based on current scoring method
        scoring_method = SystemSettings.get_setting('scoring_method', 'average_score')

        # Get all active round categories and judges for this round
        active_round_categories = RoundCategory.query.filter_by(round_id=round_id).join(Category).filter(Category.is_active==True).all()
        # Get all judges for rank calculation (excluding disabled judges)
        all_judges = db.session.query(User).filter(
            User.role == 'judge',
            User.is_active == True,
            ~User.id.in_(excluded_judge_ids) if excluded_judge_ids else True,
            User.id.in_(
                db.session.query(Score.judge_id).filter(
                    Score.round_category_id.in_([rc.id for rc in active_round_categories]),
                    Score.is_submitted == True
                ).distinct()
            )
        ).all()

        # Recalculate scores for each participation
        for participation in all_participations:
            total_score = 0
            total_weighted_score = 0
            category_count = 0

            for rc in active_round_categories:
                contestant_scores = Score.query.filter_by(
                    contestant_id=participation.contestant_id,
                    round_category_id=rc.id,
                    is_submitted=True
                ).all()

                if contestant_scores:
                    if scoring_method == 'average_rank':
                        total_rank = 0
                        judge_count = 0

                        for judge in all_judges:
                            judge_scores = Score.query.filter_by(
                                judge_id=judge.id,
                                round_category_id=rc.id,
                                is_submitted=True
                            ).order_by(Score.raw_score.desc()).all()

                            for rank, score in enumerate(judge_scores, 1):
                                if score.contestant_id == participation.contestant_id:
                                    total_rank += rank
                                    judge_count += 1
                                    break

                        if judge_count > 0:
                            category_score = total_rank / judge_count
                            category_weighted = category_score * rc.category.weight
                        else:
                            category_score = 999
                            category_weighted = category_score * rc.category.weight

                    elif scoring_method == 'total_score':
                        category_score = sum(s.raw_score for s in contestant_scores)
                        category_weighted = sum(s.weighted_score for s in contestant_scores)
                    else:  # average_score (default)
                        category_score = sum(s.raw_score for s in contestant_scores) / len(contestant_scores)
                        category_weighted = sum(s.weighted_score for s in contestant_scores) / len(contestant_scores)

                    total_score += category_score
                    total_weighted_score += category_weighted
                    category_count += 1

            if category_count > 0:
                if scoring_method == 'average_score':
                    participation.total_score = total_score / category_count
                else:  # total_score or average_rank
                    participation.total_score = total_score
            else:
                participation.total_score = 0

        # Group by division and rank within division by total score
        division_data = {}
        for participation in all_participations:
            div_id = participation.contestant.division_id
            div_name = participation.contestant.division.name
            if div_id not in division_data:
                division_data[div_id] = {
                    'name': div_name,
                    'contestants': []
                }
            division_data[div_id]['contestants'].append(participation)

        # Sort contestants within each division by total score and assign division rank
        for div_id, div_data in division_data.items():
            if scoring_method == 'average_rank':
                div_data['contestants'].sort(key=lambda x: x.total_score or 999)  # Lower rank is better
            else:
                div_data['contestants'].sort(key=lambda x: x.total_score or 0, reverse=True)  # Higher score is better

            for idx, contestant in enumerate(div_data['contestants']):
                contestant.division_rank = idx + 1

            # Store in division_rankings for template
            division_rankings[div_id] = {
                'name': div_data['name'],
                'contestants': div_data['contestants']
            }

        # Calculate category rankings per division
        if selected_round:
            round_categories = RoundCategory.query.filter_by(round_id=round_id).join(Category).order_by(Category.order).all()

            for rc in round_categories:
                category_division_rankings[rc.category.id] = {
                    'category': rc.category,
                    'divisions': {},
                    'male_scores': [],
                    'female_scores': []
                }

                # Group by gender (male/female) for this category
                male_scores = []
                female_scores = []

                for participation in all_participations:
                    div_name = participation.contestant.division.name.lower()
                    contestant_scores = Score.query.filter_by(
                        contestant_id=participation.contestant_id,
                        round_category_id=rc.id,
                        is_submitted=True
                    ).all()

                    if contestant_scores:
                        # Calculate score based on selected method
                        scoring_method = SystemSettings.get_setting('scoring_method', 'average_score')
                        # Get all judges for rank calculation (excluding disabled judges)
                        all_judges = db.session.query(User).filter(
                            User.role == 'judge',
                            User.is_active == True,
                            ~User.id.in_(excluded_judge_ids) if excluded_judge_ids else True,
                            User.id.in_(
                                db.session.query(Score.judge_id).filter(
                                    Score.round_category_id == rc.id,
                                    Score.is_submitted == True
                                ).distinct()
                            )
                        ).all()

                        if scoring_method == 'average_rank':
                            # Calculate average rank per judge
                            total_rank = 0
                            judge_count = 0

                            for judge in all_judges:
                                # Get all scores from this judge for this round category
                                judge_scores = Score.query.filter_by(
                                    judge_id=judge.id,
                                    round_category_id=rc.id,
                                    is_submitted=True
                                ).order_by(Score.raw_score.desc()).all()

                                # Find this contestant's rank among this judge's scores
                                for rank, score in enumerate(judge_scores, 1):
                                    if score.contestant_id == participation.contestant_id:
                                        total_rank += rank
                                        judge_count += 1
                                        break

                            if judge_count > 0:
                                avg_score = total_rank / judge_count  # Average rank (lower is better)
                                weighted_score = avg_score * rc.category.weight
                            else:
                                avg_score = 999  # High rank for no scores
                                weighted_score = avg_score * rc.category.weight

                        elif scoring_method == 'total_score':
                            avg_score = sum(s.raw_score for s in contestant_scores)
                            weighted_score = sum(s.weighted_score for s in contestant_scores)
                        else:  # average_score (default)
                            avg_score = sum(s.raw_score for s in contestant_scores) / len(contestant_scores)
                            weighted_score = sum(s.weighted_score for s in contestant_scores) / len(contestant_scores)

                        score_data = {
                            'participation': participation,
                            'score': avg_score,
                            'weighted_score': weighted_score
                        }

                        if 'male' in div_name and 'female' not in div_name:
                            male_scores.append(score_data)
                        elif 'female' in div_name:
                            female_scores.append(score_data)

                # Sort and rank by gender
                male_scores.sort(key=lambda x: x['score'], reverse=True)
                female_scores.sort(key=lambda x: x['score'], reverse=True)

                for idx, score_data in enumerate(male_scores):
                    score_data['category_rank'] = idx + 1
                for idx, score_data in enumerate(female_scores):
                    score_data['category_rank'] = idx + 1

                category_division_rankings[rc.category.id]['male_scores'] = male_scores
                category_division_rankings[rc.category.id]['female_scores'] = female_scores

                # Group by division for this category (original logic)
                for div_id, div_data in division_data.items():
                    division_scores = []

                    for participation in div_data['contestants']:
                        # Get scores for this category from this contestant
                        contestant_scores = Score.query.filter_by(
                            contestant_id=participation.contestant_id,
                            round_category_id=rc.id,
                            is_submitted=True
                        ).all()

                        if contestant_scores:
                            scoring_method = SystemSettings.get_setting('scoring_method', 'average_score')
                            # Get all judges for rank calculation (excluding disabled judges)
                            all_judges = db.session.query(User).filter(
                                User.role == 'judge',
                                User.is_active == True,
                                ~User.id.in_(excluded_judge_ids) if excluded_judge_ids else True,
                                User.id.in_(
                                    db.session.query(Score.judge_id).filter(
                                        Score.round_category_id == rc.id,
                                        Score.is_submitted == True
                                    ).distinct()
                                )
                            ).all()

                            if scoring_method == 'average_rank':
                                # Calculate average rank for this category
                                total_rank = 0
                                judge_count = 0

                                for judge in all_judges:
                                    judge_scores = Score.query.filter_by(
                                        judge_id=judge.id,
                                        round_category_id=rc.id,
                                        is_submitted=True
                                    ).order_by(Score.raw_score.desc()).all()

                                    for rank, score in enumerate(judge_scores, 1):
                                        if score.contestant_id == participation.contestant_id:
                                            total_rank += rank
                                            judge_count += 1
                                            break

                                if judge_count > 0:
                                    avg_score = total_rank / judge_count
                                    weighted_score = avg_score * rc.category.weight
                                else:
                                    avg_score = 999
                                    weighted_score = avg_score * rc.category.weight

                            elif scoring_method == 'total_score':
                                avg_score = sum(s.raw_score for s in contestant_scores)
                                weighted_score = sum(s.weighted_score for s in contestant_scores)
                            else:  # average_score (default)
                                avg_score = sum(s.raw_score for s in contestant_scores) / len(contestant_scores)
                                weighted_score = sum(s.weighted_score for s in contestant_scores) / len(contestant_scores)

                            division_scores.append({
                                'participation': participation,
                                'score': avg_score,
                                'weighted_score': weighted_score
                            })

                    # Sort scores within each division for this category
                    division_scores.sort(key=lambda x: x['score'], reverse=True)

                    # Assign category rank within division
                    for idx, score_data in enumerate(division_scores):
                        score_data['category_rank'] = idx + 1

                    if division_scores:
                        category_division_rankings[rc.category.id]['divisions'][div_id] = {
                            'name': div_data['name'],
                            'scores': division_scores
                        }

        # Calculate category winners (top male and female for each category)
        if selected_round:
            round_categories = RoundCategory.query.filter_by(round_id=round_id).join(Category).order_by(Category.order).all()

            for rc in round_categories:
                category_name = rc.category.name
                category_winners[category_name] = {'male': None, 'female': None}

                # Get male winner for this category
                male_scores = []
                for participation in all_participations:
                    div_name = participation.contestant.division.name.lower()
                    if 'male' in div_name and 'female' not in div_name:
                        contestant_scores = Score.query.filter_by(
                            contestant_id=participation.contestant_id,
                            round_category_id=rc.id,
                            is_submitted=True
                        ).all()

                        if contestant_scores:
                            scoring_method = SystemSettings.get_setting('scoring_method', 'average_score')
                            # Get all judges for rank calculation (excluding disabled judges)
                            all_judges = db.session.query(User).filter(
                                User.role == 'judge',
                                User.is_active == True,
                                ~User.id.in_(excluded_judge_ids) if excluded_judge_ids else True,
                                User.id.in_(
                                    db.session.query(Score.judge_id).filter(
                                        Score.round_category_id == rc.id,
                                        Score.is_submitted == True
                                    ).distinct()
                                )
                            ).all()

                            if scoring_method == 'average_rank':
                                total_rank = 0
                                judge_count = 0
                                for judge in all_judges:
                                    judge_scores = Score.query.filter_by(
                                        judge_id=judge.id,
                                        round_category_id=rc.id,
                                        is_submitted=True
                                    ).order_by(Score.raw_score.desc()).all()
                                    for rank, score in enumerate(judge_scores, 1):
                                        if score.contestant_id == participation.contestant_id:
                                            total_rank += rank
                                            judge_count += 1
                                            break
                                avg_score = total_rank / judge_count if judge_count > 0 else 999
                            elif scoring_method == 'total_score':
                                avg_score = sum(s.raw_score for s in contestant_scores)
                            else:  # average_score
                                avg_score = sum(s.raw_score for s in contestant_scores) / len(contestant_scores)

                            male_scores.append({
                                'participation': participation,
                                'score': avg_score
                            })

                if male_scores:
                    male_scores.sort(key=lambda x: x['score'], reverse=True)
                    category_winners[category_name]['male'] = male_scores[0]

                # Get female winner for this category
                female_scores = []
                for participation in all_participations:
                    div_name = participation.contestant.division.name.lower()
                    if 'female' in div_name:
                        contestant_scores = Score.query.filter_by(
                            contestant_id=participation.contestant_id,
                            round_category_id=rc.id,
                            is_submitted=True
                        ).all()

                        if contestant_scores:
                            scoring_method = SystemSettings.get_setting('scoring_method', 'average_score')
                            # Get all judges for rank calculation (excluding disabled judges)
                            all_judges = db.session.query(User).filter(
                                User.role == 'judge',
                                User.is_active == True,
                                ~User.id.in_(excluded_judge_ids) if excluded_judge_ids else True,
                                User.id.in_(
                                    db.session.query(Score.judge_id).filter(
                                        Score.round_category_id == rc.id,
                                        Score.is_submitted == True
                                    ).distinct()
                                )
                            ).all()

                            if scoring_method == 'average_rank':
                                total_rank = 0
                                judge_count = 0
                                for judge in all_judges:
                                    judge_scores = Score.query.filter_by(
                                        judge_id=judge.id,
                                        round_category_id=rc.id,
                                        is_submitted=True
                                    ).order_by(Score.raw_score.desc()).all()
                                    for rank, score in enumerate(judge_scores, 1):
                                        if score.contestant_id == participation.contestant_id:
                                            total_rank += rank
                                            judge_count += 1
                                            break
                                avg_score = total_rank / judge_count if judge_count > 0 else 999
                            elif scoring_method == 'total_score':
                                avg_score = sum(s.raw_score for s in contestant_scores)
                            else:  # average_score
                                avg_score = sum(s.raw_score for s in contestant_scores) / len(contestant_scores)

                            female_scores.append({
                                'participation': participation,
                                'score': avg_score
                            })

                if female_scores:
                    female_scores.sort(key=lambda x: x['score'], reverse=True)
                    category_winners[category_name]['female'] = female_scores[0]

    # Get detailed scores data for the detailed view
    detailed_data = {}
    judges = []
    categories = []
    contestants = []

    if round_id:
        # Get all judges who scored in this round (excluding disabled judges)
        judges_query = db.session.query(User).filter(
            User.role == 'judge',
            User.is_active == True,
            ~User.id.in_(excluded_judge_ids) if excluded_judge_ids else True,
            User.id.in_(
                db.session.query(Score.judge_id).join(RoundCategory).filter(
                    RoundCategory.round_id == round_id,
                    Score.is_submitted == True
                ).distinct()
            )
        )

        # Filter by category if specified
        if category_id:
            judges_query = judges_query.filter(
                User.id.in_(
                    db.session.query(Score.judge_id).join(RoundCategory).filter(
                        RoundCategory.round_id == round_id,
                        RoundCategory.category_id == category_id,
                        Score.is_submitted == True
                    ).distinct()
                )
            )

        judges = judges_query.order_by(User.username).all()

        # Get categories for this round
        categories_query = db.session.query(Category).join(RoundCategory).filter(
            RoundCategory.round_id == round_id,
            Category.is_active == True
        )

        # Filter by specific category if selected
        if category_id:
            categories_query = categories_query.filter(Category.id == category_id)

        categories = categories_query.order_by(Category.order).all()

        # Get all contestants in this round
        contestants_query = db.session.query(Contestant).join(RoundParticipation).filter(
            RoundParticipation.round_id == round_id,
            Contestant.is_active == True
        ).order_by(Contestant.division_id, Contestant.number)

        if division_id:
            contestants_query = contestants_query.filter(Contestant.division_id == division_id)

        contestants = contestants_query.all()

        # Build detailed scoring matrix
        for contestant in contestants:
            detailed_data[contestant.id] = {
                'contestant': contestant,
                'categories': {}
            }

            for category in categories:
                detailed_data[contestant.id]['categories'][category.id] = {
                    'category': category,
                    'judges': {}
                }

                # Get round_category_id
                round_category = RoundCategory.query.filter_by(
                    round_id=round_id,
                    category_id=category.id
                ).first()

                if round_category:
                    for judge in judges:
                        score = Score.query.filter_by(
                            judge_id=judge.id,
                            contestant_id=contestant.id,
                            round_category_id=round_category.id,
                            is_submitted=True
                        ).first()

                        detailed_data[contestant.id]['categories'][category.id]['judges'][judge.id] = {
                            'judge': judge,
                            'score': score
                        }

    # Get scoring method setting
    scoring_method = SystemSettings.get_setting('scoring_method', 'average_score')

    return render_template('admin/results.html',
                         rounds=rounds,
                         divisions=divisions,
                         all_categories=all_categories,
                         results=results,
                         overall_winners=overall_winners,
                         division_rankings=division_rankings,
                         category_division_rankings=category_division_rankings,
                         category_winners=category_winners,
                         detailed_data=detailed_data,
                         judges=judges,
                         categories=categories,
                         contestants=contestants,
                         selected_round_id=round_id,
                         selected_division_id=division_id,
                         selected_category_id=category_id,
                         scoring_method=scoring_method,
                         SystemSettings=SystemSettings)

@admin_bp.route('/results/export/pdf')
@login_required
@admin_required
def export_results_pdf():
    round_id = request.args.get('round_id', type=int)
    division_id = request.args.get('division_id', type=int)

    if not round_id:
        flash('Please select a round to export.', 'error')
        return redirect(url_for('admin.results'))

    pdf_content = export_to_pdf(round_id, division_id)

    response = make_response(pdf_content)
    response.headers['Content-Type'] = 'application/pdf'
    response.headers['Content-Disposition'] = f'attachment; filename=results_round_{round_id}.pdf'

    return response

@admin_bp.route('/results/export/csv')
@login_required
@admin_required
def export_results_csv():
    round_id = request.args.get('round_id', type=int)
    division_id = request.args.get('division_id', type=int)

    if not round_id:
        flash('Please select a round to export.', 'error')
        return redirect(url_for('admin.results'))

    csv_content = export_to_csv(round_id, division_id)

    response = make_response(csv_content)
    response.headers['Content-Type'] = 'text/csv'
    response.headers['Content-Disposition'] = f'attachment; filename=results_round_{round_id}.csv'

    return response

@admin_bp.route('/scores/detailed')
@login_required
@admin_required
def detailed_scores():
    round_id = request.args.get('round_id', type=int)
    division_id = request.args.get('division_id', type=int)
    category_id = request.args.get('category_id', type=int)

    rounds = Round.query.order_by(Round.round_number).all()
    divisions = Division.query.filter_by(is_active=True).order_by(Division.name).all()
    all_categories = Category.query.filter_by(is_active=True).order_by(Category.order).all()

    detailed_data = {}
    judges = []
    categories = []
    contestants = []

    # Get list of disabled judge IDs from SystemSettings
    disabled_judges_setting = SystemSettings.get_setting('disabled_judges', '[]')
    try:
        excluded_judge_ids = json.loads(disabled_judges_setting)
    except:
        excluded_judge_ids = []

    if round_id:
        selected_round = Round.query.get(round_id)

        # Get all judges who scored in this round (excluding disabled judges)
        judges_query = db.session.query(User).filter(
            User.role == 'judge',
            User.is_active == True,
            ~User.id.in_(excluded_judge_ids) if excluded_judge_ids else True,
            User.id.in_(
                db.session.query(Score.judge_id).join(RoundCategory).filter(
                    RoundCategory.round_id == round_id,
                    Score.is_submitted == True
                ).distinct()
            )
        )

        # Filter by category if specified
        if category_id:
            judges_query = judges_query.filter(
                User.id.in_(
                    db.session.query(Score.judge_id).join(RoundCategory).filter(
                        RoundCategory.round_id == round_id,
                        RoundCategory.category_id == category_id,
                        Score.is_submitted == True
                    ).distinct()
                )
            )

        judges = judges_query.order_by(User.username).all()

        # Get categories for this round
        categories_query = db.session.query(Category).join(RoundCategory).filter(
            RoundCategory.round_id == round_id,
            Category.is_active == True
        )

        # Filter by specific category if selected
        if category_id:
            categories_query = categories_query.filter(Category.id == category_id)

        categories = categories_query.order_by(Category.order).all()

        # Get all contestants in this round
        contestants_query = db.session.query(Contestant).join(RoundParticipation).filter(
            RoundParticipation.round_id == round_id,
            Contestant.is_active == True
        ).order_by(Contestant.division_id, Contestant.number)

        if division_id:
            contestants_query = contestants_query.filter(Contestant.division_id == division_id)

        contestants = contestants_query.all()

        # Build detailed scoring matrix
        for contestant in contestants:
            detailed_data[contestant.id] = {
                'contestant': contestant,
                'categories': {}
            }

            for category in categories:
                detailed_data[contestant.id]['categories'][category.id] = {
                    'category': category,
                    'judges': {}
                }

                # Get round_category_id
                round_category = RoundCategory.query.filter_by(
                    round_id=round_id,
                    category_id=category.id
                ).first()

                if round_category:
                    for judge in judges:
                        score = Score.query.filter_by(
                            judge_id=judge.id,
                            contestant_id=contestant.id,
                            round_category_id=round_category.id,
                            is_submitted=True
                        ).first()

                        detailed_data[contestant.id]['categories'][category.id]['judges'][judge.id] = {
                            'judge': judge,
                            'score': score
                        }

    return render_template('admin/detailed_scores.html',
                         rounds=rounds,
                         divisions=divisions,
                         all_categories=all_categories,
                         detailed_data=detailed_data,
                         judges=judges,
                         categories=categories,
                         contestants=contestants,
                         selected_round_id=round_id,
                         selected_division_id=division_id,
                         selected_category_id=category_id)

@admin_bp.route('/scores/detailed/export/pdf')
@login_required
@admin_required
def export_detailed_scores_pdf():
    from utils import export_detailed_scores_to_pdf

    round_id = request.args.get('round_id', type=int)
    division_id = request.args.get('division_id', type=int)
    category_id = request.args.get('category_id', type=int)

    if not round_id:
        flash('Please select a round to export.', 'error')
        return redirect(url_for('admin.detailed_scores'))

    pdf_content = export_detailed_scores_to_pdf(round_id, division_id, category_id)

    response = make_response(pdf_content)
    response.headers['Content-Type'] = 'application/pdf'
    response.headers['Content-Disposition'] = f'attachment; filename=detailed_scores_round_{round_id}.pdf'

    return response

@admin_bp.route('/scores/detailed/export/csv')
@login_required
@admin_required
def export_detailed_scores_csv():
    from utils import export_detailed_scores_to_csv

    round_id = request.args.get('round_id', type=int)
    division_id = request.args.get('division_id', type=int)
    category_id = request.args.get('category_id', type=int)

    if not round_id:
        flash('Please select a round to export.', 'error')
        return redirect(url_for('admin.detailed_scores'))

    csv_content = export_detailed_scores_to_csv(round_id, division_id, category_id)

    response = make_response(csv_content)
    response.headers['Content-Type'] = 'text/csv'
    response.headers['Content-Disposition'] = f'attachment; filename=detailed_scores_round_{round_id}.csv'

    return response

# Judge Management Routes
@admin_bp.route('/judges/<int:judge_id>/toggle', methods=['POST'])
@login_required
@admin_required
def toggle_judge(judge_id):
    judge = User.query.get_or_404(judge_id)
    if judge.role != 'judge':
        flash('Invalid judge ID.', 'error')
        return redirect(url_for('admin.judges'))

    # Toggle judge's active status
    judge.is_active = not judge.is_active
    db.session.commit()

    status = 'activated' if judge.is_active else 'deactivated'
    flash(f'Judge "{judge.username}" has been {status}.', 'success')

    # If judge is being deactivated, also add them to the disabled list
    # If judge is being activated, remove them from the disabled list
    disabled_judges_setting = SystemSettings.get_setting('disabled_judges', '[]')
    try:
        excluded_judge_ids = json.loads(disabled_judges_setting)
    except:
        excluded_judge_ids = []

    if not judge.is_active:
        if judge.id not in excluded_judge_ids:
            excluded_judge_ids.append(judge.id)
    else:
        if judge.id in excluded_judge_ids:
            excluded_judge_ids.remove(judge.id)

    SystemSettings.set_setting('disabled_judges', json.dumps(excluded_judge_ids), 'List of judge IDs to exclude from calculations', 'json', False)

    return redirect(url_for('admin.judges'))

@admin_bp.route('/judges/<int:judge_id>/reset_password', methods=['POST'])
@login_required
@admin_required
def reset_judge_password(judge_id):
    judge = User.query.get_or_404(judge_id)
    if judge.role != 'judge':
        flash('Invalid judge ID.', 'error')
        return redirect(url_for('admin.judges'))

    new_password = request.form.get('new_password')
    if not new_password:
        flash('New password is required.', 'error')
        return redirect(url_for('admin.judges'))

    judge.password_hash = generate_password_hash(new_password)
    db.session.commit()

    flash(f'Password reset for judge "{judge.username}".', 'success')
    return redirect(url_for('admin.judges'))

@admin_bp.route('/judges/<int:judge_id>/edit', methods=['POST'])
@login_required
@admin_required
def edit_judge(judge_id):
    judge = User.query.get_or_404(judge_id)
    if judge.role != 'judge':
        flash('Invalid judge ID.', 'error')
        return redirect(url_for('admin.judges'))

    first_name = request.form.get('first_name', '')
    last_name = request.form.get('last_name', '')
    email = request.form.get('email')

    if not email:
        flash('Email is required.', 'error')
        return redirect(url_for('admin.judges'))

    # Check if email is already taken by another user
    existing_user = User.query.filter_by(email=email).first()
    if existing_user and existing_user.id != judge.id:
        flash('Email already exists.', 'error')
        return redirect(url_for('admin.judges'))

    judge.email = email

    # Update or create judge profile
    if judge.judge_profile:
        judge.judge_profile.first_name = first_name
        judge.judge_profile.last_name = last_name
    else:
        judge_profile = Judge(
            user_id=judge.id,
            first_name=first_name,
            last_name=last_name
        )
        db.session.add(judge_profile)

    db.session.commit()
    flash(f'Judge "{judge.username}" updated successfully.', 'success')
    return redirect(url_for('admin.judges'))

@admin_bp.route('/judges/<int:judge_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_judge(judge_id):
    judge = User.query.get_or_404(judge_id)
    if judge.role != 'judge':
        flash('Invalid judge ID.', 'error')
        return redirect(url_for('admin.judges'))

    # Check if judge has submitted scores
    has_scores = Score.query.filter_by(judge_id=judge_id, is_submitted=True).first()
    if has_scores:
        flash('Cannot delete judge who has submitted scores. Deactivate instead.', 'error')
        return redirect(url_for('admin.judges'))

    judge_number = None
    judge_name = judge.username
    
    # Get the judge profile and number before deletion
    judge_profile = Judge.query.filter_by(user_id=judge_id).first()
    if judge_profile:
        judge_number = judge_profile.judge_number
        # Delete judge profile first
        db.session.delete(judge_profile)
    
    # Remove judge from disabled judges list if present
    disabled_judges_setting = SystemSettings.get_setting('disabled_judges', '[]')
    try:
        disabled_judges_list = json.loads(disabled_judges_setting)
        if judge_id in disabled_judges_list:
            disabled_judges_list.remove(judge_id)
            SystemSettings.set_setting('disabled_judges', json.dumps(disabled_judges_list), 'List of judge IDs to exclude from calculations', 'json', False)
    except:
        pass
    
    # Delete the user account
    db.session.delete(judge)
    db.session.commit()

    # Log the deletion
    log_audit(
        user_id=current_user.id,
        action='delete_judge',
        table_name='user',
        record_id=judge_id,
        reason=f'Judge "{judge_name}" (#{judge_number}) deleted by {current_user.username}. Judge number is now available for reuse.'
    )

    flash_msg = f'Judge "{judge_name}" deleted successfully.'
    if judge_number:
        flash_msg += f' Judge number #{judge_number} is now available for reuse.'
    flash(flash_msg, 'success')
    
    return redirect(url_for('admin.judges'))

# Category Management Routes
@admin_bp.route('/categories/<int:category_id>/edit', methods=['POST'])
@login_required
@admin_required
def edit_category(category_id):
    category = Category.query.get_or_404(category_id)

    name = request.form.get('name')
    description = request.form.get('description', '')
    weight = request.form.get('weight', 1.0, type=float)
    criteria = request.form.get('criteria', '')
    min_score = request.form.get('min_score', type=float) if request.form.get('min_score') else None
    max_score = request.form.get('max_score', type=float) if request.form.get('max_score') else None

    if not name:
        flash('Category name is required.', 'error')
        return redirect(url_for('admin.categories'))

    # Validate score range if both are provided
    if min_score is not None and max_score is not None and min_score >= max_score:
        flash('Minimum score must be less than maximum score.', 'error')
        return redirect(url_for('admin.categories'))

    category.name = name
    category.description = description
    category.weight = weight / 100.0  # Convert percentage to decimal
    category.criteria = criteria
    category.min_score = min_score
    category.max_score = max_score

    db.session.commit()
    flash(f'Category "{name}" updated successfully.', 'success')
    return redirect(url_for('admin.categories'))

@admin_bp.route('/categories/<int:category_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_category(category_id):
    category = Category.query.get_or_404(category_id)

    # Check if category is being used in any rounds
    round_categories = RoundCategory.query.filter_by(category_id=category_id).first()
    if round_categories:
        flash('Cannot delete category that is being used in rounds.', 'error')
        return redirect(url_for('admin.categories'))

    category.is_active = False
    db.session.commit()
    flash(f'Category "{category.name}" deleted successfully.', 'success')
    return redirect(url_for('admin.categories'))

@admin_bp.route('/categories/<int:category_id>/move_up', methods=['POST'])
@login_required
@admin_required
def move_category_up(category_id):
    category = Category.query.get_or_404(category_id)

    # Find the category with the next lower order
    prev_category = Category.query.filter(
        Category.order < category.order,
        Category.is_active == True
    ).order_by(Category.order.desc()).first()

    if prev_category:
        # Swap orders
        category.order, prev_category.order = prev_category.order, category.order
        db.session.commit()
        flash(f'Category "{category.name}" moved up.', 'success')
    else:
        flash('Category is already at the top.', 'info')

    return redirect(url_for('admin.categories'))

@admin_bp.route('/categories/<int:category_id>/move_down', methods=['POST'])
@login_required
@admin_required
def move_category_down(category_id):
    category = Category.query.get_or_404(category_id)

    # Find the category with the next higher order
    next_category = Category.query.filter(
        Category.order > category.order,
        Category.is_active == True
    ).order_by(Category.order.asc()).first()

    if next_category:
        # Swap orders
        category.order, next_category.order = next_category.order, category.order
        db.session.commit()
        flash(f'Category "{category.name}" moved down.', 'success')
    else:
        flash('Category is already at the bottom.', 'info')

    return redirect(url_for('admin.categories'))

# Contestant Management Routes
@admin_bp.route('/contestants/<int:contestant_id>/edit', methods=['POST'])
@login_required
@admin_required
def edit_contestant(contestant_id):
    contestant = Contestant.query.get_or_404(contestant_id)

    name = request.form.get('name')
    photo_url = request.form.get('photo_url', '')

    if not name:
        flash('Contestant name is required.', 'error')
        return redirect(url_for('admin.contestants'))

    contestant.name = name
    contestant.photo_url = photo_url if photo_url else None

    db.session.commit()
    flash(f'Contestant "{name}" updated successfully.', 'success')
    return redirect(url_for('admin.contestants'))

@admin_bp.route('/contestants/<int:contestant_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_contestant(contestant_id):
    contestant = Contestant.query.get_or_404(contestant_id)

    # Check if contestant has scores
    has_scores = Score.query.filter_by(contestant_id=contestant_id).first()
    if has_scores:
        flash('Cannot delete contestant who has submitted scores. Deactivate instead.', 'error')
        return redirect(url_for('admin.contestants'))

    division_id = contestant.division_id
    deleted_number = contestant.number

    # Delete the contestant completely
    db.session.delete(contestant)
    db.session.commit()

    # Reassign numbers for remaining contestants in the same division
    remaining_contestants = Contestant.query.filter_by(
        division_id=division_id, 
        is_active=True
    ).filter(Contestant.number > deleted_number).order_by(Contestant.number).all()

    # Move all contestants with higher numbers down by one
    for remaining_contestant in remaining_contestants:
        remaining_contestant.number -= 1

    db.session.commit()

    # Log the deletion
    log_audit(
        user_id=current_user.id,
        action='delete_contestant',
        table_name='contestant',
        record_id=contestant_id,
        reason=f'Contestant "{contestant.name}" deleted and numbers reassigned by {current_user.username}'
    )

    flash(f'Contestant "{contestant.name}" deleted successfully. Contestant numbers have been reassigned.', 'success')
    return redirect(url_for('admin.contestants'))



# Settings Management Routes
@admin_bp.route('/admin/profile/update', methods=['POST'])
@login_required
@admin_required
def update_admin_profile():
    """Update admin profile (username, email, password)"""
    from werkzeug.security import check_password_hash, generate_password_hash

    admin_username = request.form.get('admin_username', '').strip()
    admin_email = request.form.get('admin_email', '').strip()
    current_password = request.form.get('current_password', '')
    new_password = request.form.get('new_password', '').strip()

    if not admin_username or not admin_email or not current_password:
        flash('Username, email, and current password are required.', 'error')
        return redirect(url_for('admin.settings'))

    # Verify current password
    if not check_password_hash(current_user.password_hash, current_password):
        flash('Current password is incorrect.', 'error')
        return redirect(url_for('admin.settings'))

    try:
        # Check if username is taken by another user
        if admin_username != current_user.username:
            existing_user = User.query.filter_by(username=admin_username).first()
            if existing_user:
                flash('Username is already taken.', 'error')
                return redirect(url_for('admin.settings'))

        # Check if email is taken by another user
        if admin_email != current_user.email:
            existing_email = User.query.filter_by(email=admin_email).first()
            if existing_email:
                flash('Email is already taken.', 'error')
                return redirect(url_for('admin.settings'))

        # Update profile
        current_user.username = admin_username
        current_user.email = admin_email

        # Update password if provided
        if new_password:
            if len(new_password) < 6:
                flash('New password must be at least 6 characters long.', 'error')
                return redirect(url_for('admin.settings'))
            current_user.password_hash = generate_password_hash(new_password)

        db.session.commit()

        # Log the change
        log_audit(
            user_id=current_user.id,
            action='update_admin_profile',
            table_name='user',
            record_id=current_user.id,
            reason=f'Admin updated profile: username={admin_username}, email={admin_email}'
        )

        flash('Admin profile updated successfully.', 'success')

    except Exception as e:
        db.session.rollback()
        flash(f'Error updating profile: {str(e)}', 'error')

    return redirect(url_for('admin.settings'))

@admin_bp.route('/settings')
@login_required
@admin_required
def settings():
    settings = SystemSettings.query.order_by(SystemSettings.key).all()

    # Get current scoring settings
    min_score = SystemSettings.get_setting('min_score', 0)
    max_score = SystemSettings.get_setting('max_score', 100)
    scoring_method = SystemSettings.get_setting('scoring_method', 'average_score')
    round_scoring = SystemSettings.get_setting('round_scoring', 'reset')

    # Get current theme settings
    theme_settings = {
        'theme_mode': SystemSettings.get_setting('theme_mode', 'dark'),
        'primary_color': SystemSettings.get_setting('primary_color', '#2c3e50'),
        'accent_color': SystemSettings.get_setting('accent_color', '#3498db')
    }

    # Get disabled judges setting
    disabled_judges_setting = SystemSettings.get_setting('disabled_judges', '[]')
    try:
        disabled_judges_list = json.loads(disabled_judges_setting)
    except:
        disabled_judges_list = []
    disabled_judges = User.query.filter(User.id.in_(disabled_judges_list), User.role == 'judge').all()

    return render_template('admin/settings.html',
                         settings=settings,
                         min_score=min_score,
                         max_score=max_score,
                         scoring_method=scoring_method,
                         round_scoring=round_scoring,
                         theme_settings=theme_settings,
                         disabled_judges=disabled_judges)

@admin_bp.route('/settings/create', methods=['POST'])
@login_required
@admin_required
def create_setting():
    key = request.form.get('key')
    value = request.form.get('value')
    description = request.form.get('description', '')
    setting_type = request.form.get('setting_type', 'text')
    is_public = request.form.get('is_public') == 'on'

    if not key:
        flash('Setting key is required.', 'error')
        return redirect(url_for('admin.settings'))

    if SystemSettings.query.filter_by(key=key).first():
        flash('Setting with this key already exists.', 'error')
        return redirect(url_for('admin.settings'))

    SystemSettings.set_setting(key, value, description, setting_type, is_public)
    flash(f'Setting "{key}" created successfully.', 'success')
    return redirect(url_for('admin.settings'))

@admin_bp.route('/settings/<int:setting_id>/edit', methods=['POST'])
@login_required
@admin_required
def edit_setting(setting_id):
    setting = SystemSettings.query.get_or_404(setting_id)

    value = request.form.get('value')
    description = request.form.get('description', '')
    is_public = request.form.get('is_public') == 'on'

    setting.value = value
    setting.description = description
    setting.is_public = is_public
    setting.updated_at = datetime.utcnow()

    db.session.commit()
    flash(f'Setting "{setting.key}" updated successfully.', 'success')
    return redirect(url_for('admin.settings'))

@admin_bp.route('/settings/<int:setting_id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_setting(setting_id):
    setting = SystemSettings.query.get_or_404(setting_id)
    db.session.delete(setting)
    db.session.commit()
    flash(f'Setting "{setting.key}" deleted successfully.', 'success')
    return redirect(url_for('admin.settings'))

@admin_bp.route('/settings/pageant', methods=['POST'])
@login_required
@admin_required
def update_pageant_settings():
    pageant_name = request.form.get('pageant_name')
    pageant_year = request.form.get('pageant_year')
    pageant_logo = request.form.get('pageant_logo', '')
    header_image = request.form.get('header_image', '')

    if not pageant_name or not pageant_year:
        flash('Pageant name and year are required.', 'error')
        return redirect(url_for('admin.settings'))

    # Update pageant settings
    SystemSettings.set_setting('pageant_name', pageant_name, 'Name of the pageant event', 'text', True)
    SystemSettings.set_setting('pageant_year', pageant_year, 'Year of the pageant', 'text', True)
    SystemSettings.set_setting('pageant_logo', pageant_logo, 'URL to pageant logo', 'text', True)
    SystemSettings.set_setting('header_image', header_image, 'URL to header background image', 'text', True)

    flash('Pageant branding updated successfully.', 'success')
    return redirect(url_for('admin.settings'))

@admin_bp.route('/settings/theme', methods=['POST'])
@login_required
@admin_required
def update_theme_settings():
    if request.is_json:
        # Handle AJAX theme toggle
        data = request.get_json()
        theme_mode = data.get('theme_mode', 'dark')
        SystemSettings.set_setting('theme_mode', theme_mode, 'Current theme mode', 'text', True)
        return {'status': 'success'}
    else:
        # Handle form submission
        theme_mode = request.form.get('theme_mode', 'dark')
        primary_color = request.form.get('primary_color', '#2c3e50')
        accent_color = request.form.get('accent_color', '#3498db')

        SystemSettings.set_setting('theme_mode', theme_mode, 'Current theme mode', 'text', True)
        SystemSettings.set_setting('primary_color', primary_color, 'Primary theme color', 'text', True)
        SystemSettings.set_setting('accent_color', accent_color, 'Accent color for highlights', 'text', True)

        flash('Theme settings updated successfully.', 'success')
        return redirect(url_for('admin.settings'))

@admin_bp.route('/settings/scoring', methods=['POST'])
@login_required
@admin_required
def update_scoring_settings():
    min_score = request.form.get('min_score', type=float)
    max_score = request.form.get('max_score', type=float)
    scoring_method = request.form.get('scoring_method')
    round_scoring = request.form.get('round_scoring')

    if min_score is None or max_score is None:
        flash('Score range values are required.', 'error')
        return redirect(url_for('admin.settings'))

    if min_score >= max_score:
        flash('Minimum score must be less than maximum score.', 'error')
        return redirect(url_for('admin.settings'))

    # Update scoring settings
    SystemSettings.set_setting('min_score', str(min_score), 'Minimum score value', 'number', False)
    SystemSettings.set_setting('max_score', str(max_score), 'Maximum score value', 'number', False)
    SystemSettings.set_setting('scoring_method', scoring_method, 'Method used for calculating final scores', 'text', False)
    SystemSettings.set_setting('round_scoring', round_scoring, 'How scores are handled between rounds', 'text', False)

    flash('Scoring settings updated successfully.', 'success')
    return redirect(url_for('admin.settings'))

# Database Management Routes
@admin_bp.route('/database')
@login_required
@admin_required
def database_management():
    # Get database statistics
    stats = {
        'users': User.query.count(),
        'divisions': Division.query.count(),
        'contestants': Contestant.query.count(),
        'categories': Category.query.count(),
        'rounds': Round.query.count(),
        'judges': Judge.query.count(),
        'scores': Score.query.count(),
        'audit_logs': AuditLog.query.count(),
        'settings': SystemSettings.query.count()
    }
    return render_template('admin/database.html', stats=stats)

@admin_bp.route('/database/initialize', methods=['POST'])
@login_required
@admin_required
def initialize_database():
    try:
        # Create all tables
        db.create_all()

        # Create default settings if they don't exist
        default_settings = [
            ('pageant_name', 'Beauty Pageant Competition', 'Name of the pageant event', 'text', True),
            ('pageant_year', '2024', 'Year of the pageant', 'text', True),
            ('scoring_system', 'weighted', 'Scoring system type (weighted/simple)', 'text', False),
            ('max_score', '100', 'Maximum score per category', 'number', False),
            ('min_score', '0', 'Minimum score per category', 'number', False),
            ('enable_photos', 'true', 'Enable contestant photos', 'boolean', False),
            ('backup_enabled', 'true', 'Enable automatic backups', 'boolean', False),
            ('results_public', 'false', 'Make results publicly viewable', 'boolean', False),
            ('min_score', '0', 'Minimum score value allowed', 'number', False),
            ('max_score', '100', 'Maximum score value allowed', 'number', False),
            ('scoring_method', 'average_score', 'Method for calculating final scores (average_score, average_rank, total_score)', 'text', False),
            ('round_scoring', 'reset', 'How scores are handled between rounds (reset, accumulate)', 'text', False),
            ('disabled_judges', '[]', 'List of judge IDs to exclude from calculations', 'json', False)
        ]

        for key, value, description, setting_type, is_public in default_settings:
            if not SystemSettings.query.filter_by(key=key).first():
                SystemSettings.set_setting(key, value, description, setting_type, is_public)

        # Create default categories if none exist
        if Category.query.count() == 0:
            default_categories = [
                ('Evening Gown', 'Elegance and poise in evening wear', 25.0, 1),
                ('Swimwear', 'Physical fitness and confidence', 25.0, 2),
                ('Talent', 'Individual talent performance', 25.0, 3),
                ('Interview', 'Communication and personality', 25.0, 4),
            ]

            for name, description, weight, order in default_categories:
                category = Category(
                    name=name,
                    description=description,
                    weight=weight / 100.0,
                    order=order
                )
                db.session.add(category)

        db.session.commit()
        flash('Database initialized successfully with default settings and categories.', 'success')

    except Exception as e:
        db.session.rollback()
        flash(f'Database initialization failed: {str(e)}', 'error')

    return redirect(url_for('admin.database_management'))

@admin_bp.route('/database/export')
@login_required
@admin_required
def export_database():
    try:
        # Create a temporary file for the export
        temp_file = tempfile.NamedTemporaryFile(mode='w+b', suffix='.zip', delete=False)

        with zipfile.ZipFile(temp_file.name, 'w', zipfile.ZIP_DEFLATED) as zipf:
            # Export each table as CSV in dependency order
            tables = [
                ('settings', SystemSettings.query.all()),
                ('users', User.query.all()),
                ('divisions', Division.query.all()),
                ('categories', Category.query.all()),
                ('contestants', Contestant.query.all()),
                ('judges', Judge.query.all()),
                ('rounds', Round.query.all()),
                ('round_categories', RoundCategory.query.all()),
                ('round_participations', RoundParticipation.query.all()),
                ('scores', Score.query.all()),
                ('audit_logs', AuditLog.query.all()),
            ]

            for table_name, records in tables:
                # Create CSV content
                output = io.StringIO()
                writer = csv.writer(output)

                if records:
                    # Write headers
                    headers = [column.name for column in records[0].__table__.columns]
                    writer.writerow(headers)

                    # Write data
                    for record in records:
                        row = []
                        for column in record.__table__.columns:
                            value = getattr(record, column.name)
                            if isinstance(value, datetime):
                                value = value.isoformat() if value else ''
                            elif value is None:
                                value = ''
                            elif isinstance(value, bool):
                                value = str(value).lower()
                            else:
                                value = str(value)
                            row.append(value)
                        writer.writerow(row)
                else:
                    # Write headers only for empty tables using actual model columns
                    if table_name == 'settings':
                        headers = [column.name for column in SystemSettings.__table__.columns]
                    elif table_name == 'users':
                        headers = [column.name for column in User.__table__.columns]
                    elif table_name == 'divisions':
                        headers = [column.name for column in Division.__table__.columns]
                    elif table_name == 'categories':
                        headers = [column.name for column in Category.__table__.columns]
                    elif table_name == 'contestants':
                        headers = [column.name for column in Contestant.__table__.columns]
                    elif table_name == 'judges':
                        headers = [column.name for column in Judge.__table__.columns]
                    elif table_name == 'rounds':
                        headers = [column.name for column in Round.__table__.columns]
                    elif table_name == 'round_categories':
                        headers = [column.name for column in RoundCategory.__table__.columns]
                    elif table_name == 'round_participations':
                        headers = [column.name for column in RoundParticipation.__table__.columns]
                    elif table_name == 'scores':
                        headers = [column.name for column in Score.__table__.columns]
                    elif table_name == 'audit_logs':
                        headers = [column.name for column in AuditLog.__table__.columns]
                    else:
                        headers = []

                    if headers:
                        writer.writerow(headers)

                # Add to zip
                zipf.writestr(f'{table_name}.csv', output.getvalue())

            # Add metadata
            metadata = {
                'export_date': datetime.utcnow().isoformat(),
                'exported_by': current_user.username,
                'pageant_name': SystemSettings.get_setting('pageant_name', 'Unknown'),
                'pageant_year': SystemSettings.get_setting('pageant_year', 'Unknown'),
                'version': '2.1',
                'tables_exported': [table[0] for table in tables],
                'record_counts': {table[0]: len(table[1]) for table in tables},
                'export_type': 'full_database'
            }
            zipf.writestr('metadata.json', json.dumps(metadata, indent=2))

        # Read the file content
        with open(temp_file.name, 'rb') as f:
            content = f.read()

        # Clean up
        import os
        os.unlink(temp_file.name)

        # Log the export
        log_audit(
            user_id=current_user.id,
            action='database_export',
            table_name='all',
            record_id=None,
            reason=f'Full database export by {current_user.username}'
        )

        # Create response
        response = make_response(content)
        response.headers['Content-Type'] = 'application/zip'
        filename = f"pageant_export_{datetime.now().strftime('%Y%m%d_%H%M%S')}.zip"
        response.headers['Content-Disposition'] = f'attachment; filename={filename}'

        return response

    except Exception as e:
        flash(f'Export failed: {str(e)}', 'error')
        return redirect(url_for('admin.database_management'))

@admin_bp.route('/database/import', methods=['POST'])
@login_required
@admin_required
def import_database():
    if 'file' not in request.files:
        flash('No file selected.', 'error')
        return redirect(url_for('admin.database_management'))

    file = request.files['file']
    if file.filename == '':
        flash('No file selected.', 'error')
        return redirect(url_for('admin.database_management'))

    if not file.filename.endswith('.zip'):
        flash('Please upload a ZIP file.', 'error')
        return redirect(url_for('admin.database_management'))

    try:
        # Save uploaded file temporarily
        temp_file = tempfile.NamedTemporaryFile(suffix='.zip', delete=False)
        file.save(temp_file.name)

        imported_tables = []
        id_mappings = {}  # Track old_id -> new_id mappings
        import_mode = request.form.get('import_mode', 'merge')  # merge or replace

        with zipfile.ZipFile(temp_file.name, 'r') as zipf:
            # Check metadata and validate export
            try:
                metadata_content = zipf.read('metadata.json')
                metadata = json.loads(metadata_content)
                export_version = metadata.get('version', '1.0')
                pageant_name = metadata.get('pageant_name', 'Unknown')
                export_date = metadata.get('export_date', 'Unknown')

                flash(f'Importing data from: {pageant_name} (exported on {export_date[:10]}, version {export_version})', 'info')

                # Validate export format
                if float(export_version) < 2.0:
                    flash('Warning: This export is from an older version. Some data may not import correctly.', 'warning')

            except Exception as e:
                flash('Warning: Could not read export metadata. Proceeding with caution.', 'warning')

            # Import in dependency order to maintain relationships

            # 1. Import settings first
            if 'settings.csv' in zipf.namelist():
                settings_content = zipf.read('settings.csv').decode('utf-8')
                settings_reader = csv.DictReader(io.StringIO(settings_content))

                settings_imported = 0
                for row in settings_reader:
                    if row.get('key'):  # Skip empty rows
                        try:
                            # Only import non-sensitive settings or if explicitly allowed
                            sensitive_keys = ['admin_password', 'secret_key', 'database_url']
                            if row['key'] not in sensitive_keys:
                                SystemSettings.set_setting(
                                    row['key'],
                                    row.get('value', ''),
                                    row.get('description', ''),
                                    row.get('setting_type', 'text'),
                                    row.get('is_public', 'false').lower() == 'true'
                                )
                                settings_imported += 1
                        except Exception as e:
                            print(f"Failed to import setting {row.get('key')}: {e}")

                if settings_imported > 0:
                    imported_tables.append(f'settings ({settings_imported} items)')

            # 2. Import users (but skip admin users to avoid conflicts)
            if 'users.csv' in zipf.namelist():
                users_content = zipf.read('users.csv').decode('utf-8')
                users_reader = csv.DictReader(io.StringIO(users_content))
                id_mappings['users'] = {}

                users_imported = 0
                for row in users_reader:
                    if row.get('username') and row.get('role', 'judge') != 'admin':  # Skip admin users
                        existing_user = User.query.filter_by(username=row['username']).first()
                        if not existing_user:
                            try:
                                user = User(
                                    username=row['username'],
                                    email=row.get('email', ''),
                                    password_hash=row.get('password_hash', ''),
                                    role=row.get('role', 'judge'),
                                    is_active=row.get('is_active', 'true').lower() == 'true'
                                )
                                db.session.add(user)
                                db.session.flush()  # Get the new ID
                                id_mappings['users'][int(row['id'])] = user.id
                                users_imported += 1
                            except Exception as e:
                                print(f"Failed to import user {row.get('username')}: {e}")
                        else:
                            # Map existing user
                            id_mappings['users'][int(row['id'])] = existing_user.id

                if users_imported > 0:
                    imported_tables.append(f'users ({users_imported} new)')

            # 3. Import divisions
            if 'divisions.csv' in zipf.namelist():
                divisions_content = zipf.read('divisions.csv').decode('utf-8')
                divisions_reader = csv.DictReader(io.StringIO(divisions_content))
                id_mappings['divisions'] = {}

                divisions_imported = 0
                for row in divisions_reader:
                    if row.get('name'):  # Skip empty rows
                        existing = Division.query.filter_by(name=row['name']).first()
                        if not existing:
                            try:
                                division = Division(
                                    name=row['name'],
                                    description=row.get('description', ''),
                                    is_active=row.get('is_active', 'true').lower() == 'true'
                                )
                                db.session.add(division)
                                db.session.flush()
                                id_mappings['divisions'][int(row['id'])] = division.id
                                divisions_imported += 1
                            except Exception as e:
                                print(f"Failed to import division {row.get('name')}: {e}")
                        else:
                            # Update existing division
                            if import_mode == 'merge':
                                existing.description = row.get('description', existing.description)
                                existing.is_active = row.get('is_active', 'true').lower() == 'true'
                            id_mappings['divisions'][int(row['id'])] = existing.id

                if divisions_imported > 0:
                    imported_tables.append(f'divisions ({divisions_imported} new)')

            # 4. Import categories
            if 'categories.csv' in zipf.namelist():
                categories_content = zipf.read('categories.csv').decode('utf-8')
                categories_reader = csv.DictReader(io.StringIO(categories_content))
                id_mappings['categories'] = {}

                categories_imported = 0
                for row in categories_reader:
                    if row.get('name'):  # Skip empty rows
                        existing = Category.query.filter_by(name=row['name']).first()
                        if not existing:
                            try:
                                category = Category(
                                    name=row['name'],
                                    description=row.get('description', ''),
                                    weight=float(row.get('weight', 1.0)),
                                    criteria=row.get('criteria', ''),
                                    order=int(row.get('order', 0)),
                                    is_active=row.get('is_active', 'true').lower() == 'true'
                                )
                                db.session.add(category)
                                db.session.flush()
                                id_mappings['categories'][int(row['id'])] = category.id
                                categories_imported += 1
                            except Exception as e:
                                print(f"Failed to import category {row.get('name')}: {e}")
                        else:
                            # Update existing category
                            if import_mode == 'merge':
                                existing.description = row.get('description', existing.description)
                                existing.weight = float(row.get('weight', existing.weight))
                                existing.criteria = row.get('criteria', existing.criteria)
                                existing.order = int(row.get('order', existing.order))
                                existing.is_active = row.get('is_active', 'true').lower() == 'true'
                            id_mappings['categories'][int(row['id'])] = existing.id

                if categories_imported > 0:
                    imported_tables.append(f'categories ({categories_imported} new)')

            # 5. Import contestants
            if 'contestants.csv' in zipf.namelist():
                contestants_content = zipf.read('contestants.csv').decode('utf-8')
                contestants_reader = csv.DictReader(io.StringIO(contestants_content))
                id_mappings['contestants'] = {}

                contestants_imported = 0
                for row in contestants_reader:
                    if row.get('name') and row.get('division_id'):
                        division_id = id_mappings['divisions'].get(int(row['division_id']))
                        if division_id:
                            try:
                                # Check for existing contestant with same number in same division
                                existing = Contestant.query.filter_by(
                                    number=int(row['number']),
                                    division_id=division_id,
                                    is_active=True
                                ).first()

                                if not existing:
                                    contestant = Contestant(
                                        number=int(row['number']),
                                        name=row['name'],
                                        division_id=division_id,
                                        photo_url=row.get('photo_url') if row.get('photo_url') else None,
                                        is_active=row.get('is_active', 'true').lower() == 'true'
                                    )
                                    db.session.add(contestant)
                                    db.session.flush()
                                    id_mappings['contestants'][int(row['id'])] = contestant.id
                                    contestants_imported += 1
                                else:
                                    # Map to existing contestant
                                    id_mappings['contestants'][int(row['id'])] = existing.id
                            except Exception as e:
                                print(f"Failed to import contestant {row.get('name')}: {e}")

                if contestants_imported > 0:
                    imported_tables.append(f'contestants ({contestants_imported} new)')

            # Continue with remaining imports...
            # 6-10 follow similar pattern with improved error handling and validation

            # 6. Import judges (scores will be mapped later)
            if 'judges.csv' in zipf.namelist():
                judges_content = zipf.read('judges.csv').decode('utf-8')
                judges_reader = csv.DictReader(io.StringIO(judges_content))
                id_mappings['judges'] = {}

                judges_imported = 0
                for row in judges_reader:
                    if row.get('user_id') and row.get('user_id') in id_mappings.get('users', {}):
                        user_id = id_mappings['users'][int(row['user_id'])]
                        existing_judge = Judge.query.filter_by(user_id=user_id).first()
                        if not existing_judge:
                            try:
                                judge = Judge(
                                    user_id=user_id,
                                    first_name=row.get('first_name', ''),
                                    last_name=row.get('last_name', '')
                                )
                                db.session.add(judge)
                                db.session.flush()
                                id_mappings['judges'][int(row['id'])] = judge.id
                                judges_imported += 1
                            except Exception as e:
                                print(f"Failed to import judge for user_id {user_id}: {e}")
                        else:
                            if import_mode == 'merge':
                                existing_judge.first_name = row.get('first_name', existing_judge.first_name)
                                existing_judge.last_name = row.get('last_name', existing_judge.last_name)
                            id_mappings['judges'][int(row['id'])] = existing_judge.id

                if judges_imported > 0:
                    imported_tables.append(f'judges ({judges_imported} new)')

            # 7. Import rounds
            if 'rounds.csv' in zipf.namelist():
                rounds_content = zipf.read('rounds.csv').decode('utf-8')
                rounds_reader = csv.DictReader(io.StringIO(rounds_content))
                id_mappings['rounds'] = {}

                rounds_imported = 0
                for row in rounds_reader:
                    if row.get('name'):
                        existing = Round.query.filter_by(name=row['name'], round_number=int(row.get('round_number'))).first()
                        if not existing:
                            try:
                                round_obj = Round(
                                    name=row['name'],
                                    description=row.get('description', ''),
                                    round_number=int(row.get('round_number')),
                                    is_active=row.get('is_active', 'false').lower() == 'true',
                                    is_locked=row.get('is_locked', 'false').lower() == 'true',
                                    is_completed=row.get('is_completed', 'false').lower() == 'true',
                                    top_n_advance=int(row.get('top_n_advance')) if row.get('top_n_advance') else None
                                )
                                db.session.add(round_obj)
                                db.session.flush()
                                id_mappings['rounds'][int(row['id'])] = round_obj.id
                                rounds_imported += 1
                            except Exception as e:
                                print(f"Failed to import round {row.get('name')}: {e}")
                        else:
                            if import_mode == 'merge':
                                existing.description = row.get('description', existing.description)
                                existing.is_active = row.get('is_active', 'false').lower() == 'true'
                                existing.is_locked = row.get('is_locked', 'false').lower() == 'true'
                                existing.is_completed = row.get('is_completed', 'false').lower() == 'true'
                                existing.top_n_advance = int(row.get('top_n_advance')) if row.get('top_n_advance') else existing.top_n_advance
                            id_mappings['rounds'][int(row['id'])] = existing.id

                if rounds_imported > 0:
                    imported_tables.append(f'rounds ({rounds_imported} new)')

            # 8. Import round categories
            if 'round_categories.csv' in zipf.namelist():
                rc_content = zipf.read('round_categories.csv').decode('utf-8')
                rc_reader = csv.DictReader(io.StringIO(rc_content))
                rc_imported = 0
                for row in rc_reader:
                    if row.get('round_id') and row.get('category_id'):
                        round_id = id_mappings['rounds'].get(int(row['round_id']))
                        category_id = id_mappings['categories'].get(int(row['category_id']))
                        if round_id and category_id:
                            existing = RoundCategory.query.filter_by(round_id=round_id, category_id=category_id).first()
                            if not existing:
                                try:
                                    rc = RoundCategory(
                                        round_id=round_id,
                                        category_id=category_id,
                                        is_locked=row.get('is_locked', 'false').lower() == 'true'
                                    )
                                    db.session.add(rc)
                                    rc_imported += 1
                                except Exception as e:
                                    print(f"Failed to import round category mapping for round {round_id}, category {category_id}: {e}")

                if rc_imported > 0:
                    imported_tables.append(f'round_categories ({rc_imported} new)')

            # 9. Import round participations
            if 'round_participations.csv' in zipf.namelist():
                rp_content = zipf.read('round_participations.csv').decode('utf-8')
                rp_reader = csv.DictReader(io.StringIO(rp_content))
                rp_imported = 0
                for row in rp_reader:
                    if row.get('round_id') and row.get('contestant_id'):
                        round_id = id_mappings['rounds'].get(int(row['round_id']))
                        contestant_id = id_mappings['contestants'].get(int(row['contestant_id']))
                        if round_id and contestant_id:
                            existing = RoundParticipation.query.filter_by(round_id=round_id, contestant_id=contestant_id).first()
                            if not existing:
                                try:
                                    rp = RoundParticipation(
                                        round_id=round_id,
                                        contestant_id=contestant_id,
                                        rank=int(row.get('rank')) if row.get('rank') else None,
                                        total_score=float(row.get('total_score')) if row.get('total_score') else None,
                                        final_score=float(row.get('final_score')) if row.get('final_score') else None,
                                        final_rank=int(row.get('final_rank')) if row.get('final_rank') else None,
                                        advanced_from_previous=row.get('advanced_from_previous', 'true').lower() == 'true'
                                    )
                                    db.session.add(rp)
                                    rp_imported += 1
                                except Exception as e:
                                    print(f"Failed to import round participation for round {round_id}, contestant {contestant_id}: {e}")

                if rp_imported > 0:
                    imported_tables.append(f'round_participations ({rp_imported} new)')

            # 10. Import scores
            if 'scores.csv' in zipf.namelist():
                scores_content = zipf.read('scores.csv').decode('utf-8')
                scores_reader = csv.DictReader(io.StringIO(scores_content))
                scores_imported = 0
                for row in scores_reader:
                    if row.get('contestant_id') and row.get('round_category_id') and row.get('judge_id'):
                        contestant_id = id_mappings['contestants'].get(int(row['contestant_id']))
                        round_category_id = None
                        # Need to find the correct round_category_id based on round_id and category_id from the original export
                        original_round_id = int(row['round_id']) if 'round_id' in row else None
                        original_category_id = int(row['category_id']) if 'category_id' in row else None

                        if original_round_id and original_category_id:
                            mapped_round_id = id_mappings['rounds'].get(original_round_id)
                            mapped_category_id = id_mappings['categories'].get(original_category_id)
                            if mapped_round_id and mapped_category_id:
                                rc = RoundCategory.query.filter_by(round_id=mapped_round_id, category_id=mapped_category_id).first()
                                if rc:
                                    round_category_id = rc.id

                        judge_id = id_mappings['users'].get(int(row['judge_id'])) # Map original judge ID to user ID

                        if contestant_id and round_category_id and judge_id:
                            try:
                                score = Score(
                                    contestant_id=contestant_id,
                                    round_category_id=round_category_id,
                                    judge_id=judge_id,
                                    raw_score=float(row.get('raw_score')) if row.get('raw_score') else None,
                                    weighted_score=float(row.get('weighted_score')) if row.get('weighted_score') else None,
                                    is_submitted=row.get('is_submitted', 'true').lower() == 'true',
                                    submitted_at=datetime.fromisoformat(row['submitted_at']) if row.get('submitted_at') else None
                                )
                                db.session.add(score)
                                scores_imported += 1
                            except Exception as e:
                                print(f"Failed to import score for contestant {contestant_id}, judge {judge_id}: {e}")

                if scores_imported > 0:
                    imported_tables.append(f'scores ({scores_imported} new)')

            # 11. Import audit logs (no mapping needed for these)
            if 'audit_logs.csv' in zipf.namelist():
                audit_content = zipf.read('audit_logs.csv').decode('utf-8')
                audit_reader = csv.DictReader(io.StringIO(audit_content))
                audit_imported = 0
                for row in audit_reader:
                    try:
                        audit_log = AuditLog(
                            user_id=int(row['user_id']) if row.get('user_id') else None,
                            action=row.get('action'),
                            table_name=row.get('table_name'),
                            record_id=int(row['record_id']) if row.get('record_id') else None,
                            old_values=row.get('old_values'),
                            new_values=row.get('new_values'),
                            reason=row.get('reason'),
                            timestamp=datetime.fromisoformat(row['timestamp']) if row.get('timestamp') else datetime.utcnow()
                        )
                        db.session.add(audit_log)
                        audit_imported += 1
                    except Exception as e:
                        print(f"Failed to import audit log entry: {e}")

                if audit_imported > 0:
                    imported_tables.append(f'audit_logs ({audit_imported} new)')


        # Commit all changes
        db.session.commit()

        # Log the import
        log_audit(
            user_id=current_user.id,
            action='database_import',
            table_name='all',
            record_id=None,
            reason=f'Database import by {current_user.username} - Tables: {", ".join(imported_tables)}'
        )

        # Clean up
        import os
        os.unlink(temp_file.name)

        if imported_tables:
            flash(f'Successfully imported: {", ".join(imported_tables)}', 'success')
        else:
            flash('Import completed but no new data was added (all data already exists)', 'info')

    except Exception as e:
        db.session.rollback()
        # Clean up temp file on error
        try:
            import os
            os.unlink(temp_file.name)
        except:
            pass
        flash(f'Import failed: {str(e)}', 'error')

    return redirect(url_for('admin.database_management'))

@admin_bp.route('/database/reset_scoring', methods=['POST'])
@login_required
@admin_required
def reset_scoring_and_rounds():
    confirmation = request.form.get('confirmation')
    if confirmation != 'RESET SCORING':
        flash('Invalid confirmation. Type "RESET SCORING" to confirm.', 'error')
        return redirect(url_for('admin.database_management'))

    try:
        # Delete all scoring data and reset rounds
        Score.query.delete()
        RoundParticipation.query.delete()

        # Reset all rounds to inactive, unlocked, and not completed
        rounds = Round.query.all()
        for round_obj in rounds:
            round_obj.is_active = False
            round_obj.is_locked = False
            round_obj.is_completed = False

        # Reset all round categories to unlocked
        round_categories = RoundCategory.query.all()
        for rc in round_categories:
            rc.is_locked = False

        # Clear judge finalization status
        SystemSettings.set_setting('finalized_judges', '[]', 'List of judges who have finalized their scores', 'json', False)

        # Clear round update notifications
        SystemSettings.set_setting('last_round_update', '', 'Last round update timestamp', 'text', False)
        SystemSettings.set_setting('round_update_message', '', 'Latest round update message', 'text', False)

        # Clear disabled judges list
        SystemSettings.set_setting('disabled_judges', '[]', 'List of judge IDs to exclude from calculations', 'json', False)

        db.session.commit()

        # Log the reset
        log_audit(
            user_id=current_user.id,
            action='reset_scoring_rounds',
            table_name='all',
            record_id=None,
            reason=f'Scoring and rounds reset by {current_user.username}'
        )

        flash('Scoring data and rounds reset successfully. All rounds are now inactive and ready to be reactivated.', 'success')

    except Exception as e:
        db.session.rollback()
        flash(f'Reset failed: {str(e)}', 'error')

    return redirect(url_for('admin.database_management'))

@admin_bp.route('/database/reset', methods=['POST'])
@login_required
@admin_required
def reset_database():
    confirmation = request.form.get('confirmation')
    if confirmation != 'RESET DATABASE':
        flash('Invalid confirmation. Type "RESET DATABASE" to confirm.', 'error')
        return redirect(url_for('admin.database_management'))

    try:
        # Delete all data but keep structure
        Score.query.delete()
        RoundParticipation.query.delete()
        RoundCategory.query.delete()
        Round.query.delete()
        Judge.query.delete()
        Contestant.query.delete()
        Category.query.delete()
        Division.query.delete()

        # Keep admin users and core settings
        User.query.filter(User.role != 'admin').delete()
        AuditLog.query.delete()

        db.session.commit()
        flash('Database reset successfully. Admin users and core settings preserved.', 'success')

    except Exception as e:
        db.session.rollback()
        flash(f'Database reset failed: {str(e)}', 'error')

    return redirect(url_for('admin.database_management'))