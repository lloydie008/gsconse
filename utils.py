from app import db
from models import Round, RoundParticipation, Score, Contestant, Category, Division, RoundCategory, User, SystemSettings
from sqlalchemy import func
import csv
import io
from datetime import datetime
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter, landscape, A4
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.pdfgen import canvas

def calculate_round_results(round_id):
    """Calculate total scores and rankings for a round"""
    round_obj = Round.query.get(round_id)
    if not round_obj:
        return False

    # Get all contestants participating in this round
    participations = RoundParticipation.query.filter_by(round_id=round_id).all()

    for participation in participations:
        # Calculate total weighted score for this contestant across all categories
        total_score = db.session.query(func.sum(Score.weighted_score)).filter_by(
            contestant_id=participation.contestant_id
        ).join(Score.round_category).filter_by(round_id=round_id).scalar() or 0.0

        participation.total_score = total_score

    db.session.commit()

    # Calculate rankings within each division
    divisions = Division.query.filter_by(is_active=True).all()

    for division in divisions:
        # Get participations for this division, ordered by total score
        division_participations = db.session.query(RoundParticipation).join(Contestant).filter(
            RoundParticipation.round_id == round_id,
            Contestant.division_id == division.id
        ).order_by(RoundParticipation.total_score.desc()).all()

        # Assign rankings
        for rank, participation in enumerate(division_participations, 1):
            participation.rank = rank

    db.session.commit()
    return True

def advance_contestants(round_id, top_n):
    """Advance top N contestants from each division to the next round"""
    current_round = Round.query.get(round_id)
    if not current_round:
        return False

    # Find or create next round
    next_round = Round.query.filter_by(round_number=current_round.round_number + 1).first()
    if not next_round:
        return False

    divisions = Division.query.filter_by(is_active=True).all()

    for division in divisions:
        # Get top N contestants from this division
        top_contestants = db.session.query(RoundParticipation).join(Contestant).filter(
            RoundParticipation.round_id == round_id,
            Contestant.division_id == division.id,
            RoundParticipation.rank <= top_n
        ).all()

        # Add them to next round
        for participation in top_contestants:
            # Check if already in next round
            existing = RoundParticipation.query.filter_by(
                round_id=next_round.id,
                contestant_id=participation.contestant_id
            ).first()

            if not existing:
                next_participation = RoundParticipation(
                    round_id=next_round.id,
                    contestant_id=participation.contestant_id,
                    advanced_from_previous=True
                )
                db.session.add(next_participation)

    db.session.commit()
    return True

def export_to_csv(round_id, division_id=None):
    """Export round results to CSV format"""
    output = io.StringIO()
    writer = csv.writer(output)

    # Get round info
    round_obj = Round.query.get(round_id)
    if not round_obj:
        return ""

    # Write header
    writer.writerow([f"Results for {round_obj.name}"])
    writer.writerow([f"Generated on: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"])
    writer.writerow([])

    # Get results
    query = db.session.query(RoundParticipation).join(Contestant).filter(
        RoundParticipation.round_id == round_id
    )

    if division_id:
        query = query.filter(Contestant.division_id == division_id)

    results = query.order_by(Contestant.division_id, RoundParticipation.rank).all()

    if results:
        # Write column headers
        writer.writerow(['Rank', 'Contestant Number', 'Contestant Name', 'Division', 'Total Score'])

        # Write data
        for result in results:
            division_name = result.contestant.division.name
            contestant_number = f"{division_name} #{result.contestant.number}"

            writer.writerow([
                result.rank,
                contestant_number,
                result.contestant.name,
                division_name,
                f"{result.total_score:.2f}"
            ])

    return output.getvalue()

def export_to_pdf(round_id, division_id=None):
    """Export round results to PDF format using WeasyPrint with gender-separated rankings"""
    try:
        from weasyprint import HTML, CSS
        from weasyprint.text.fonts import FontConfiguration
    except ImportError:
        # Fallback if WeasyPrint is not available
        return export_to_csv(round_id, division_id).encode('utf-8')

    # Get round info
    round_obj = Round.query.get(round_id)
    if not round_obj:
        return b""

    title = f"{round_obj.name} - Summary Report"

    # Get all participations for ranking calculations
    all_participations = RoundParticipation.query.filter_by(round_id=round_id).join(Contestant).all()

    # Group by division (Male/Female) and calculate rankings
    male_contestants = []
    female_contestants = []

    for participation in all_participations:
        div_name = participation.contestant.division.name.lower()
        if 'male' in div_name and 'female' not in div_name:
            male_contestants.append(participation)
        elif 'female' in div_name:
            female_contestants.append(participation)

    # Sort by total score and assign ranks
    male_contestants.sort(key=lambda x: x.total_score or 0, reverse=True)
    female_contestants.sort(key=lambda x: x.total_score or 0, reverse=True)

    for idx, contestant in enumerate(male_contestants):
        contestant.gender_rank = idx + 1
    for idx, contestant in enumerate(female_contestants):
        contestant.gender_rank = idx + 1

    # Get category rankings by gender
    active_round_categories = RoundCategory.query.filter_by(round_id=round_id).join(Category).filter(Category.is_active==True).order_by(Category.order).all()

    # Get scoring method from settings
    scoring_method = SystemSettings.get_setting('scoring_method', 'average_score')

    # Get all judges for rank calculation
    all_judges = db.session.query(User).filter(
        User.role == 'judge',
        User.is_active == True,
        User.id.in_(
            db.session.query(Score.judge_id).filter(
                Score.round_category_id.in_([rc.id for rc in active_round_categories]),
                Score.is_submitted == True
            ).distinct()
        )
    ).all()

    # Calculate scores for each category
    for rc in active_round_categories:
        male_category_scores = []
        female_category_scores = []

        # Calculate male scores for this category
        for participation in male_contestants:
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

                male_category_scores.append({
                    'participation': participation,
                    'score': avg_score,
                    'weighted_score': weighted_score
                })

        # Calculate female scores for this category
        for participation in female_contestants:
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

                female_category_scores.append({
                    'participation': participation,
                    'score': avg_score,
                    'weighted_score': weighted_score
                })

    # Calculate final overall rankings
    male_final_rankings = []
    female_final_rankings = []

    for participation in male_contestants:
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
                final_score = total_score / category_count
                final_weighted = total_weighted_score / category_count
            else:  # total_score or average_rank
                final_score = total_score
                final_weighted = total_weighted_score

            male_final_rankings.append({
                'participation': participation,
                'final_score': final_score,
                'final_weighted_score': final_weighted
            })

    for participation in female_contestants:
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
                final_score = total_score / category_count
                final_weighted = total_weighted_score / category_count
            else:  # total_score or average_rank
                final_score = total_score
                final_weighted = total_weighted_score

            female_final_rankings.append({
                'participation': participation,
                'final_score': final_score,
                'final_weighted_score': final_weighted
            })

    # Sort final rankings (ascending for ranks, descending for scores)
    if scoring_method == 'average_rank':
        male_final_rankings.sort(key=lambda x: x['final_score'])  # Lower rank is better
        female_final_rankings.sort(key=lambda x: x['final_score'])
    else:
        male_final_rankings.sort(key=lambda x: x['final_score'], reverse=True)  # Higher score is better
        female_final_rankings.sort(key=lambda x: x['final_score'], reverse=True)


    # Generate HTML with professional styling matching your image
    html_content = f"""
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="utf-8">
        <title>{title}</title>
        <style>
            body {{ 
                font-family: Arial, sans-serif; 
                margin: 15px; 
                font-size: 12px;
                background-color: white;
                line-height: 1.3;
            }}
            .header {{ 
                text-align: center; 
                margin-bottom: 20px; 
                padding-bottom: 10px;
                border-bottom: 2px solid #333;
            }}
            .header h1 {{ 
                color: #000; 
                margin-bottom: 8px; 
                font-size: 18px;
                font-weight: bold;
            }}
            .generated-date {{
                color: #666; 
                font-size: 10px;
                margin-bottom: 15px;
            }}
            .section {{ 
                margin-bottom: 20px; 
                page-break-inside: avoid; 
            }}
            .section-title {{ 
                color: #000; 
                font-size: 14px; 
                font-weight: bold;
                margin-bottom: 8px;
                margin-top: 15px;
                padding: 8px;
                border-radius: 4px;
                text-align: center;
            }}
            .male-section .section-title {{
                background-color: #e3f2fd;
                color: #1565c0;
                border: 1px solid #1976d2;
            }}
            .female-section .section-title {{
                background-color: #fce4ec;
                color: #c2185b;
                border: 1px solid #e91e63;
            }}
            .compact-table {{ 
                width: 100%; 
                border-collapse: collapse; 
                margin: 8px 0;
                border: 1px solid #000;
                font-size: 10px;
            }}
            .male-section .compact-table th {{ 
                background-color: #1976d2; 
                color: white;
                font-weight: bold; 
                font-size: 10px;
                padding: 6px;
                text-align: center;
                border: 1px solid #000;
            }}
            .female-section .compact-table th {{ 
                background-color: #e91e63; 
                color: white;
                font-weight: bold; 
                font-size: 10px;
                padding: 6px;
                text-align: center;
                border: 1px solid #000;
            }}
            .compact-table td {{ 
                padding: 4px 6px;
                text-align: center;
                border: 1px solid #000;
                font-size: 10px;
            }}
            .compact-table tr:nth-child(even) td {{ 
                background-color: #f8f9fa; 
            }}
            .compact-table tr:nth-child(odd) td {{ 
                background-color: white; 
            }}
            .rank-1 {{ background-color: #fff3cd !important; font-weight: bold; }}
            .rank-2 {{ background-color: #f8f9fa !important; font-weight: bold; }}
            .rank-3 {{ background-color: #f5c6cb !important; font-weight: bold; }}
            .two-column {{
                display: flex;
                gap: 15px;
                margin-bottom: 20px;
            }}
            .column {{
                flex: 1;
            }}
            .signatures {{ 
                margin-top: 30px; 
                page-break-inside: avoid;
            }}
            .signature-line {{ 
                border-bottom: 1px solid #000; 
                width: 180px; 
                height: 18px;
                display: inline-block;
                margin-right: 15px;
                margin-bottom: 4px;
            }}
            .signature-label {{ 
                font-size: 10px;
                color: #000;
                margin-bottom: 12px;
            }}
            @page {{ 
                size: A4; 
                margin: 12mm;
            }}
            .page-break {{ 
                page-break-before: always; 
            }}
            .avoid-break {{ 
                page-break-inside: avoid; 
            }}
            .space-efficient {{
                margin-bottom: 15px;
            }}
        </style>
    </head>
    <body>
        <div class="header">
            <h1>{title}</h1>
            <div class="generated-date">Generated on: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}</div>
        </div>
    """

    # Overall Rankings - Use two-column layout if both divisions have contestants
    if male_contestants and female_contestants:
        html_content += """
        <div class="section space-efficient">
            <div style="text-align: center; font-size: 16px; font-weight: bold; margin-bottom: 15px; color: #333;">
                OVERALL RANKINGS BY DIVISION
            </div>
            <div class="two-column">
                <div class="column male-section">
                    <div class="section-title">MALE DIVISION RANKINGS</div>
                    <table class="compact-table">
                        <thead>
                            <tr>
                                <th style="width: 15%;">Rank</th>
                                <th style="width: 55%;">Contestant</th>
                                <th style="width: 30%;">Score</th>
                            </tr>
                        </thead>
                        <tbody>
        """

        for contestant in male_final_rankings:
            contestant_name = f"#{contestant['participation'].contestant.number} {contestant['participation'].contestant.name}"
            score_value = contestant['final_score']
            rank_num = male_final_rankings.index(contestant) + 1
            rank_class = ""
            if rank_num == 1:
                rank_class = "rank-1"
            elif rank_num == 2:
                rank_class = "rank-2"
            elif rank_num == 3:
                rank_class = "rank-3"

            html_content += f"""
                        <tr class="{rank_class}">
                            <td>{rank_num}</td>
                            <td style="text-align: left; padding-left: 8px;">{contestant_name}</td>
                            <td>{score_value:.1f}</td>
                        </tr>
            """

        html_content += """
                        </tbody>
                    </table>
                </div>
                <div class="column female-section">
                    <div class="section-title">FEMALE DIVISION RANKINGS</div>
                    <table class="compact-table">
                        <thead>
                            <tr>
                                <th style="width: 15%;">Rank</th>
                                <th style="width: 55%;">Contestant</th>
                                <th style="width: 30%;">Score</th>
                            </tr>
                        </thead>
                        <tbody>
        """

        for contestant in female_final_rankings:
            contestant_name = f"#{contestant['participation'].contestant.number} {contestant['participation'].contestant.name}"
            score_value = contestant['final_score']
            rank_num = female_final_rankings.index(contestant) + 1
            rank_class = ""
            if rank_num == 1:
                rank_class = "rank-1"
            elif rank_num == 2:
                rank_class = "rank-2"
            elif rank_num == 3:
                rank_class = "rank-3"

            html_content += f"""
                        <tr class="{rank_class}">
                            <td>{rank_num}</td>
                            <td style="text-align: left; padding-left: 8px;">{contestant_name}</td>
                            <td>{score_value:.1f}</td>
                        </tr>
            """

        html_content += """
                        </tbody>
                    </table>
                </div>
            </div>
        </div>
        """
    else:
        # Single column layout if only one division has contestants
        if male_contestants:
            html_content += """
            <div class="section male-section space-efficient">
                <div class="section-title">MALE DIVISION RANKINGS</div>
                <table class="compact-table">
                    <thead>
                        <tr>
                            <th style="width: 15%;">Rank</th>
                            <th style="width: 55%;">Contestant</th>
                            <th style="width: 30%;">Total Score</th>
                        </tr>
                    </thead>
                    <tbody>
            """

            for contestant in male_final_rankings:
                contestant_name = f"#{contestant['participation'].contestant.number} {contestant['participation'].contestant.name}"
                score_value = contestant['final_score']
                rank_num = male_final_rankings.index(contestant) + 1
                rank_class = ""
                if rank_num == 1:
                    rank_class = "rank-1"
                elif rank_num == 2:
                    rank_class = "rank-2"
                elif rank_num == 3:
                    rank_class = "rank-3"

                html_content += f"""
                        <tr class="{rank_class}">
                            <td>{rank_num}</td>
                            <td style="text-align: left; padding-left: 8px;">{contestant_name}</td>
                            <td>{score_value:.1f}</td>
                        </tr>
                """

            html_content += """
                    </tbody>
                </table>
            </div>
            """

        if female_contestants:
            html_content += """
            <div class="section female-section space-efficient">
                <div class="section-title">FEMALE DIVISION RANKINGS</div>
                <table class="compact-table">
                    <thead>
                        <tr>
                            <th style="width: 15%;">Rank</th>
                            <th style="width: 55%;">Contestant</th>
                            <th style="width: 30%;">Total Score</th>
                        </tr>
                    </thead>
                    <tbody>
            """

            for contestant in female_final_rankings:
                contestant_name = f"#{contestant['participation'].contestant.number} {contestant['participation'].contestant.name}"
                score_value = contestant['final_score']
                rank_num = female_final_rankings.index(contestant) + 1
                rank_class = ""
                if rank_num == 1:
                    rank_class = "rank-1"
                elif rank_num == 2:
                    rank_class = "rank-2"
                elif rank_num == 3:
                    rank_class = "rank-3"

                html_content += f"""
                        <tr class="{rank_class}">
                            <td>{rank_num}</td>
                            <td style="text-align: left; padding-left: 8px;">{contestant_name}</td>
                            <td>{score_value:.1f}</td>
                        </tr>
                """

            html_content += """
                    </tbody>
                </table>
            </div>
            """

    # Category Winners Section - only add page break if we have many categories
    if active_round_categories and (male_contestants or female_contestants):
        # Only break page if we have more than 3 categories or many contestants
        needs_page_break = len(active_round_categories) > 3 or (len(male_contestants) + len(female_contestants)) > 20

        if needs_page_break:
            html_content += """
            <div style="page-break-before: always;"></div>
            """

        html_content += """
        <div class="section space-efficient">
            <div style="text-align: center; font-size: 16px; font-weight: bold; margin-bottom: 15px; color: #333; padding: 8px; background-color: #f8f9fa; border-radius: 4px;">
                CATEGORY WINNERS
            </div>
        </div>
        """

        # Category Winners Section
        for rc in active_round_categories:
            category_name = rc.category.name

            # Get male winner for this category
            male_scores = []
            for participation in male_contestants:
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
                        avg_score = (total_rank / judge_count) if judge_count > 0 else 999

                    elif scoring_method == 'total_score':
                        avg_score = sum(s.raw_score for s in contestant_scores)
                    else: # average_score (default)
                        avg_score = sum(s.raw_score for s in contestant_scores) / len(contestant_scores)

                    male_scores.append({
                        'participation': participation,
                        'score': avg_score
                    })

            # Get female winner for this category
            female_scores = []
            for participation in female_contestants:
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
                        avg_score = (total_rank / judge_count) if judge_count > 0 else 999

                    elif scoring_method == 'total_score':
                        avg_score = sum(s.raw_score for s in contestant_scores)
                    else: # average_score (default)
                        avg_score = sum(s.raw_score for s in contestant_scores) / len(contestant_scores)

                    female_scores.append({
                        'participation': participation,
                        'score': avg_score
                    })


            # Sort and get winners
            male_winner = None
            female_winner = None

            if male_scores:
                male_scores.sort(key=lambda x: x['score'], reverse=True)
                male_winner = male_scores[0]

            if female_scores:
                female_scores.sort(key=lambda x: x['score'], reverse=True)
                female_winner = female_scores[0]

            # Add category winner section to HTML
            if male_winner or female_winner:
                html_content += f"""
                <div class="section avoid-break" style="margin-bottom: 18px;">
                    <div style="background-color: #fff3cd; padding: 6px; margin-bottom: 8px; border-radius: 3px; text-align: center; border: 1px solid #ffc107;">
                        <h6 style="color: #856404; font-size: 12px; font-weight: bold; margin: 0;">{category_name.upper()} CATEGORY WINNERS</h6>
                    </div>
                    <table class="compact-table">
                        <thead>
                            <tr>
                                <th style="background-color: #ffc107; color: #000; width: 30%;">Division</th>
                                <th style="background-color: #ffc107; color: #000; width: 50%;">Contestant</th>
                                <th style="background-color: #ffc107; color: #000; width: 20%;">Score</th>
                            </tr>
                        </thead>
                        <tbody>
                """

                if male_winner:
                    contestant_name = f"#{male_winner['participation'].contestant.number} {male_winner['participation'].contestant.name}"
                    division_name = male_winner['participation'].contestant.division.name
                    html_content += f"""
                        <tr style="background-color: #e3f2fd;">
                            <td style="color: #1565c0; font-weight: bold;">MALE ({division_name})</td>
                            <td style="text-align: left; padding-left: 8px; color: #000;">{contestant_name}</td>
                            <td style="font-weight: bold; color: #000;">{male_winner['score']:.1f}</td>
                        </tr>
                    """

                if female_winner:
                    contestant_name = f"#{female_winner['participation'].contestant.number} {female_winner['participation'].contestant.name}"
                    division_name = female_winner['participation'].contestant.division.name
                    html_content += f"""
                        <tr style="background-color: #fce4ec;">
                            <td style="color: #c2185b; font-weight: bold;">FEMALE ({division_name})</td>
                            <td style="text-align: left; padding-left: 8px; color: #000;">{contestant_name}</td>
                            <td style="font-weight: bold; color: #000;">{female_winner['score']:.1f}</td>
                        </tr>
                    """

                html_content += """
                        </tbody>
                    </table>
                </div>
                """

        # Smart page break - only if we have many categories or previous content is heavy
        total_categories = len(active_round_categories)
        total_contestants = len(male_contestants) + len(female_contestants)

        # Only break page if we have many categories or many contestants
        if total_categories > 2 or total_contestants > 15:
            html_content += """
            <div style="page-break-before: always;"></div>
            """

        html_content += """
        <div class="section space-efficient">
            <div style="text-align: center; font-size: 16px; margin-bottom: 15px; color: #333; font-weight: bold; padding: 8px; background-color: #f8f9fa; border-radius: 4px;">
                CATEGORY RANKINGS BY DIVISION
            </div>
        </div>
        """

        # Calculate Category Rankings Per Division
        for rc in active_round_categories:
            category_name = rc.category.name

            # Group contestants by division for this category
            male_category_scores = []
            female_category_scores = []

            # Calculate male scores for this category
            for participation in male_contestants:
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
                        avg_score = (total_rank / judge_count) if judge_count > 0 else 999

                    elif scoring_method == 'total_score':
                        avg_score = sum(s.raw_score for s in contestant_scores)
                    else: # average_score (default)
                        avg_score = sum(s.raw_score for s in contestant_scores) / len(contestant_scores)

                    male_category_scores.append({
                        'participation': participation,
                        'score': avg_score
                    })

            # Calculate female scores for this category
            for participation in female_contestants:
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
                        avg_score = (total_rank / judge_count) if judge_count > 0 else 999

                    elif scoring_method == 'total_score':
                        avg_score = sum(s.raw_score for s in contestant_scores)
                    else: # average_score (default)
                        avg_score = sum(s.raw_score for s in contestant_scores) / len(contestant_scores)

                    female_category_scores.append({
                        'participation': participation,
                        'score': avg_score
                    })

            # Sort and rank within each division
            male_category_scores.sort(key=lambda x: x['score'], reverse=True)
            female_category_scores.sort(key=lambda x: x['score'], reverse=True)

            # Assign ranks
            for idx, score_data in enumerate(male_category_scores):
                score_data['category_rank'] = idx + 1
            for idx, score_data in enumerate(female_category_scores):
                score_data['category_rank'] = idx + 1


            # Add to HTML if we have scores for either division
            if male_category_scores or female_category_scores:
                html_content += f"""
                <div class="section avoid-break" style="margin-bottom: 20px;">
                    <div style="color: #000; font-size: 14px; font-weight: bold; margin-bottom: 12px; text-align: center; background-color: #e9ecef; padding: 8px; border-radius: 4px; border: 1px solid #dee2e6;">
                        {category_name.upper()} CATEGORY RANKINGS
                    </div>
                    <div class="two-column">
                """

                # Male rankings column
                if male_category_scores:
                    html_content += f"""
                    <div class="column male-section">
                        <div style="background-color: #e3f2fd; padding: 6px; margin-bottom: 8px; border-radius: 3px; border: 1px solid #1976d2;">
                            <h6 style="color: #1565c0; font-size: 12px; font-weight: bold; margin: 0; text-align: center;">MALE DIVISION</h6>
                        </div>
                        <table class="compact-table">
                            <thead>
                                <tr>
                                    <th style="width: 15%;">Rank</th>
                                    <th style="width: 60%;">Contestant</th>
                                    <th style="width: 25%;">Score</th>
                                </tr>
                            </thead>
                            <tbody>
                    """

                    for score_data in male_category_scores:
                        contestant_name = f"#{score_data['participation'].contestant.number} {score_data['participation'].contestant.name}"
                        rank_class = ""
                        if score_data['category_rank'] == 1:
                            rank_class = "rank-1"
                        elif score_data['category_rank'] == 2:
                            rank_class = "rank-2"
                        elif score_data['category_rank'] == 3:
                            rank_class = "rank-3"

                        html_content += f"""
                            <tr class="{rank_class}">
                                <td>{score_data['category_rank']}</td>
                                <td style="text-align: left; padding-left: 6px;">{contestant_name}</td>
                                <td>{score_data['score']:.1f}</td>
                            </tr>
                        """

                    html_content += """
                            </tbody>
                        </table>
                    </div>
                    """
                else:
                    html_content += """
                    <div class="column male-section">
                        <div style="background-color: #e3f2fd; padding: 6px; margin-bottom: 8px; border-radius: 3px; border: 1px solid #1976d2;">
                            <h6 style="color: #1565c0; font-size: 12px; font-weight: bold; margin: 0; text-align: center;">MALE DIVISION</h6>
                        </div>
                        <div style="padding: 15px; text-align: center; color: #666; font-style: italic; font-size: 10px;">No scores available</div>
                    </div>
                    """

                # Female rankings column
                if female_category_scores:
                    html_content += f"""
                    <div class="column female-section">
                        <div style="background-color: #fce4ec; padding: 6px; margin-bottom: 8px; border-radius: 3px; border: 1px solid #e91e63;">
                            <h6 style="color: #c2185b; font-size: 12px; font-weight: bold; margin: 0; text-align: center;">FEMALE DIVISION</h6>
                        </div>
                        <table class="compact-table">
                            <thead>
                                <tr>
                                    <th style="width: 15%;">Rank</th>
                                    <th style="width: 60%;">Contestant</th>
                                    <th style="width: 25%;">Score</th>
                                </tr>
                            </thead>
                            <tbody>
                    """

                    for score_data in female_category_scores:
                        contestant_name = f"#{score_data['participation'].contestant.number} {score_data['participation'].contestant.name}"
                        rank_class = ""
                        if score_data['category_rank'] == 1:
                            rank_class = "rank-1"
                        elif score_data['category_rank'] == 2:
                            rank_class = "rank-2"
                        elif score_data['category_rank'] == 3:
                            rank_class = "rank-3"

                        html_content += f"""
                            <tr class="{rank_class}">
                                <td>{score_data['category_rank']}</td>
                                <td style="text-align: left; padding-left: 6px;">{contestant_name}</td>
                                <td>{score_data['score']:.1f}</td>
                            </tr>
                        """

                    html_content += """
                            </tbody>
                        </table>
                    </div>
                    """
                else:
                    html_content += """
                    <div class="column female-section">
                        <div style="background-color: #fce4ec; padding: 6px; margin-bottom: 8px; border-radius: 3px; border: 1px solid #e91e63;">
                            <h6 style="color: #c2185b; font-size: 12px; font-weight: bold; margin: 0; text-align: center;">FEMALE DIVISION</h6>
                        </div>
                        <div style="padding: 15px; text-align: center; color: #666; font-style: italic; font-size: 10px;">No scores available</div>
                    </div>
                    """

                html_content += """
                    </div>
                </div>
                """



    # Judge Signatures Section
    html_content += """
        <div class="signatures">
            <div class="section-title">Judge Signatures</div>
            <br><br>
            <div class="signature-label">
                Judge Name: <span class="signature-line"></span> &nbsp;&nbsp;&nbsp; Signature: <span class="signature-line"></span>
            </div>
            <div class="signature-label">
                Judge Name: <span class="signature-line"></span> &nbsp;&nbsp;&nbsp; Signature: <span class="signature-line"></span>
            </div>
            <div class="signature-label">
                Judge Name: <span class="signature-line"></span> &nbsp;&nbsp;&nbsp; Signature: <span class="signature-line"></span>
            </div>
            <div class="signature-label">
                Judge Name: <span class="signature-line"></span> &nbsp;&nbsp;&nbsp; Signature: <span class="signature-line"></span>
            </div>
            <div class="signature-label">
                Judge Name: <span class="signature-line"></span> &nbsp;&nbsp;&nbsp; Signature: <span class="signature-line"></span>
            </div>
        </div>
    </body>
    </html>
    """

    # Generate PDF
    try:
        font_config = FontConfiguration()
        html = HTML(string=html_content)
        css = CSS(string="""
            @page {{ 
                size: A4; 
                margin: 12mm;
            }}
        """, font_config=font_config)

        pdf = html.write_pdf(stylesheets=[css], font_config=font_config)
        return pdf
    except Exception as e:
        # Fallback to CSV if PDF generation fails
        print(f"PDF generation failed: {e}")
        return export_to_csv(round_id, division_id).encode('utf-8')

def export_detailed_scores_to_pdf(round_id, division_id=None, category_id=None):
    """Export detailed judge scores to PDF with professional minimalist layout and judge signatures"""
    from models import Round, Division, User, Category, Contestant, RoundCategory, RoundParticipation, Score, SystemSettings
    from weasyprint import HTML, CSS
    from datetime import datetime
    import io
    import json

    # Get round info
    round_obj = Round.query.get(round_id)
    division = Division.query.get(division_id) if division_id else None
    category = Category.query.get(category_id) if category_id else None

    # Get pageant settings
    pageant_name = SystemSettings.get_setting('pageant_name', 'Beauty Pageant Competition')
    pageant_year = SystemSettings.get_setting('pageant_year', '2024')

    # Get judges, categories, and contestants data
    # Get excluded judges list
    excluded_judges = SystemSettings.get_setting('excluded_judges', '[]')
    try:
        excluded_judge_ids = json.loads(excluded_judges)
    except:
        excluded_judge_ids = []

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

    categories_query = db.session.query(Category).join(RoundCategory).filter(
        RoundCategory.round_id == round_id,
        Category.is_active == True
    )

    if category_id:
        categories_query = categories_query.filter(Category.id == category_id)

    categories = categories_query.order_by(Category.order).all()

    contestants_query = db.session.query(Contestant).join(RoundParticipation).filter(
        RoundParticipation.round_id == round_id,
        Contestant.is_active == True
    ).order_by(Contestant.division_id, Contestant.number)

    if division_id:
        contestants_query = contestants_query.filter(Contestant.division_id == division_id)

    contestants = contestants_query.all()

    # Build detailed scoring data
    detailed_data = {}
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

    # Build HTML content with professional minimalist design
    html_content = f"""
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="utf-8">
        <title>Detailed Judge Scores</title>
        <style>
            @page {{
                size: A4 landscape;
                margin: 15mm 10mm;
            }}

            body {{
                font-family: 'Arial', sans-serif;
                font-size: 9px;
                line-height: 1.3;
                color: #333;
                margin: 0;
                padding: 0;
            }}

            .header {{
                text-align: center;
                margin-bottom: 20px;
                border-bottom: 2px solid #333;
                padding-bottom: 15px;
            }}

            .header h1 {{
                font-size: 18px;
                font-weight: bold;
                margin: 0 0 5px 0;
                color: #000;
            }}

            .header .subtitle {{
                font-size: 11px;
                color: #666;
                margin: 0;
            }}

            .scores-table {{
                width: 100%;
                border-collapse: collapse;
                margin-bottom: 30px;
                font-size: 8px;
            }}

            .scores-table th,
            .scores-table td {{
                border: 1px solid #ddd;
                padding: 4px 2px;
                text-align: center;
                vertical-align: middle;
            }}

            .scores-table th {{
                background-color: #f8f9fa;
                font-weight: bold;
                font-size: 7px;
            }}

            .contestant-header {{
                background-color: #343a40 !important;
                color: white;
                text-align: left;
                padding-left: 8px;
                font-size: 8px;
                min-width: 120px;
            }}

            .category-header {{
                background-color: #6c757d !important;
                color: white;
                font-size: 8px;
            }}

            .judge-header {{
                background-color: #e9ecef !important;
                writing-mode: vertical-rl;
                text-orientation: mixed;
                width: 25px;
                padding: 2px 1px;
                font-size: 6px;
            }}

            .contestant-cell {{
                text-align: left;
                padding-left: 8px;
                font-weight: bold;
                background-color: #f8f9fa;
                font-size: 8px;
                max-width: 120px;
            }}

            .score-cell {{
                font-weight: bold;
                background-color: white;
            }}

            .average-header,
            .average-cell {{
                background-color: #343a40 !important;
                color: white;
                font-weight: bold;
            }}

            .signatures {{
                margin-top: 40px;
                page-break-inside: avoid;
            }}

            .signatures h3 {{
                font-size: 12px;
                font-weight: bold;
                margin-bottom: 20px;
                text-align: center;
                color: #000;
            }}

            .signature-grid {{
                display: grid;
                grid-template-columns: repeat(2, 1fr);
                gap: 30px;
                margin: 20px 0;
            }}

            .signature-item {{
                border: 1px solid #ddd;
                padding: 15px;
                min-height: 60px;
                background-color: #fafafa;
            }}

            .judge-name {{
                font-weight: bold;
                margin-bottom: 25px;
                color: #000;
            }}

            .signature-line {{
                border-bottom: 1px solid #333;
                margin-top: 25px;
                text-align: center;
                padding-top: 5px;
                font-size: 8px;
                color: #666;
            }}

            .footer {{
                margin-top: 30px;
                text-align: center;
                font-size: 8px;
                color: #666;
                border-top: 1px solid #ddd;
                padding-top: 10px;
            }}
        </style>
    </head>
    <body>
        <div class="header">
            <h1>{pageant_name} {pageant_year}</h1>
            <p class="subtitle">
                Detailed Judge Scores - Round {round_obj.round_number}: {round_obj.name}
                {f" - {division.name} Division" if division else ""}
                {f" - {category.name} Category" if category else ""}
            </p>
            <p class="subtitle">Generated on: {datetime.now().strftime('%B %d, %Y at %I:%M %p')}</p>
        </div>
    """

    if not judges or not categories or not contestants:
        html_content += """
        <div style="text-align: center; padding: 50px; color: #666;">
            <p>No scoring data available for the selected criteria.</p>
        </div>
        """
    else:
        # Build scores table
        html_content += '<table class="scores-table">'

        # Header rows
        html_content += '<thead>'

        # First header row - categories
        html_content += '<tr>'
        html_content += '<th rowspan="2" class="contestant-header">Contestant</th>'
        for category in categories:
            html_content += f'<th colspan="{len(judges)}" class="category-header">{category.name}</th>'
        html_content += '<th rowspan="2" class="average-header">Avg</th>'
        html_content += '</tr>'

        # Second header row - judges
        html_content += '<tr>'
        # Create a sorted list of judges to ensure consistent numbering
        sorted_judges = sorted(judges, key=lambda x: x.id)

        for category in categories:
            for judge_idx, judge in enumerate(sorted_judges, 1):
                display_name = f"Judge {judge_idx}"
                html_content += f'<th class="judge-header">{display_name}</th>'
        html_content += '</tr>'

        html_content += '</thead><tbody>'

        # Data rows
        for contestant_id, contestant_data in detailed_data.items():
            contestant = contestant_data['contestant']
            html_content += '<tr>'

            # Contestant info
            html_content += f'<td class="contestant-cell">{contestant.name}<br><small>#{contestant.number} - {contestant.division.name}</small></td>'

            # Scores for each category and judge
            total_scores = []
            # Create a sorted list of judges to ensure consistent numbering
            sorted_judges = sorted(judges, key=lambda x: x.id)

            for category in categories:
                for judge in sorted_judges:
                    score_data = contestant_data['categories'][category.id]['judges'][judge.id]['score']
                    if score_data:
                        score_value = f"{score_data.raw_score:.1f}"
                        total_scores.append(score_data.raw_score)
                    else:
                        score_value = "-"
                    html_content += f'<td class="score-cell">{score_value}</td>'

            # Average score
            if total_scores:
                avg_score = sum(total_scores) / len(total_scores)
                html_content += f'<td class="average-cell">{avg_score:.1f}</td>'
            else:
                html_content += '<td class="average-cell">-</td>'

            html_content += '</tr>'

        html_content += '</tbody></table>'

    # Add judge signatures section
    html_content += '<div class="signatures">'
    html_content += '<h3>JUDGE SIGNATURES</h3>'
    html_content += '<div class="signature-grid">'

    # Create a sorted list of judges to ensure consistent numbering
    sorted_judges = sorted(judges, key=lambda x: x.id)

    for judge_idx, judge in enumerate(sorted_judges, 1):
        judge_name = f"{judge.username}"
        if hasattr(judge, 'judge_profile') and judge.judge_profile:
            # Get the first (and should be only) judge profile record
            profile = judge.judge_profile[0] if judge.judge_profile else None
            if profile and (profile.first_name or profile.last_name):
                judge_name = f"{profile.first_name} {profile.last_name}".strip()

        html_content += f'''
        <div class="signature-item">
            <div class="judge-name">Judge {judge_idx}: {judge_name}</div>
            <div class="signature-line">Signature</div>
        </div>
        '''

    html_content += '</div></div>'

    # Footer
    html_content += f'''
    <div class="footer">
        <p>This document contains official scoring data for {pageant_name} {pageant_year}</p>
        <p>Document generated by Pageant Tabulation System on {datetime.now().strftime('%B %d, %Y at %I:%M %p')}</p>
    </div>
    </body>
    </html>
    '''

    # Generate PDF using WeasyPrint
    try:
        html = HTML(string=html_content)
        pdf_content = html.write_pdf()
        return pdf_content
    except Exception as e:
        # Fallback to a simple error message if WeasyPrint fails
        error_html = f"""
        <!DOCTYPE html>
        <html><body>
        <h1>PDF Generation Error</h1>
        <p>Unable to generate PDF: {str(e)}</p>
        <p>Please contact system administrator.</p>
        </body></html>
        """
        html = HTML(string=error_html)
        return html.write_pdf()

def export_detailed_scores_to_csv(round_id, division_id=None, category_id=None):
    """Export detailed judge scores to CSV"""
    from models import Round, Division, User, Category, Contestant, RoundCategory, RoundParticipation, Score, SystemSettings
    import io
    import csv
    import json

    round_obj = Round.query.get(round_id)
    division = Division.query.get(division_id) if division_id else None
    category = Category.query.get(category_id) if category_id else None

    # Get judges, categories, and contestants
    # Get excluded judges list
    excluded_judges = SystemSettings.get_setting('excluded_judges', '[]')
    try:
        excluded_judge_ids = json.loads(excluded_judges)
    except:
        excluded_judge_ids = []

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

    categories_query = db.session.query(Category).join(RoundCategory).filter(
        RoundCategory.round_id == round_id,
        Category.is_active == True
    )

    if category_id:
        categories_query = categories_query.filter(Category.id == category_id)

    categories = categories_query.order_by(Category.order).all()

    contestants_query = db.session.query(Contestant).join(RoundParticipation).filter(
        RoundParticipation.round_id == round_id,
        Contestant.is_active == True
    ).order_by(Contestant.division_id, Contestant.number)

    if division_id:
        contestants_query = contestants_query.filter(Contestant.division_id == division_id)

    contestants = contestants_query.all()

    # Build CSV content
    csv_content = f"Detailed Judge Scores - Round {round_obj.round_number}: {round_obj.name}"
    if division:
        csv_content += f" - {division.name} Division"
    csv_content += "\n"

    pageant_name = SystemSettings.get_setting('pageant_name', 'Beauty Pageant Competition')
    pageant_year = SystemSettings.get_setting('pageant_year', '2024')
    csv_content += f"{pageant_name} {pageant_year}\n"
    csv_content += f"Generated on: {datetime.now().strftime('%Y-%m-%d %H:%M')}\n\n"

    if not judges or not categories or not contestants:
        csv_content += "No data available for the selected criteria.\n"
        return csv_content

    # Header row
    header = "Contestant,Division,Number"
    # Create a sorted list of judges to ensure consistent numbering
    sorted_judges = sorted(judges, key=lambda x: x.id)

    for category in categories:
        for judge_idx, judge in enumerate(sorted_judges, 1):
            judge_name = f"{judge.username}"
            if hasattr(judge, 'judge_profile') and judge.judge_profile:
                # Get the first (and should be only) judge profile record
                profile = judge.judge_profile[0] if judge.judge_profile else None
                if profile and (profile.first_name or profile.last_name):
                    judge_name = f"{profile.first_name} {profile.last_name}".strip()

            display_name = f"Judge {judge_idx}: {judge_name}"
            header += f",{category.name} - {display_name}"
    header += ",Average Score\n"
    csv_content += header

    # Data rows
    for contestant in contestants:
        row = f"{contestant.name},{contestant.division.name},{contestant.number}"
        total_scores = []

        for category in categories:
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

                    if score:
                        row += f",{score.raw_score:.1f}"
                        total_scores.append(score.raw_score)
                    else:
                        row += ",-"

        # Calculate average
        if total_scores:
            average = sum(total_scores) / len(total_scores)
            row += f",{average:.1f}"
        else:
            row += ",-"

        row += "\n"
        csv_content += row

    # Add summary
    csv_content += f"\nSummary: {len(contestants)} contestants, {len(judges)} judges, {len(categories)} categories\n"

    return csv_content