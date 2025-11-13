"""
Admin panel views for managing government schemes
"""

from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib.auth import authenticate, login, logout
from django.contrib import messages
from django.http import JsonResponse
from django.core.paginator import Paginator
from django.db.models import Q
from django.views.decorators.csrf import csrf_exempt
from django.utils.decorators import method_decorator
from django.views import View
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework import status
from chatbot.models import AdminUser
from chatbot.models import GovernmentScheme, WebScrapingLog, Sector
from chatbot.web_scraper import scraper
import json
import logging

logger = logging.getLogger(__name__)


def admin_login(request):
    """
    Admin login view
    """
    if request.method == 'POST':
        username = request.POST.get('username')
        password = request.POST.get('password')
        
        user = authenticate(request, username=username, password=password)
        if user and hasattr(user, 'adminuser'):
            login(request, user)
            return redirect('admin_dashboard')
        else:
            messages.error(request, 'Invalid credentials or insufficient permissions.')
    
    return render(request, 'admin_panel/login.html')


def admin_logout(request):
    """
    Admin logout view
    """
    logout(request)
    return redirect('admin_login')


@login_required
def admin_dashboard(request):
    """
    Admin dashboard
    """
    try:
        admin_user = request.user.adminuser
        
        # Get statistics (model does not have is_active/created_at; keep keys stable for template)
        total_schemes = GovernmentScheme.objects.count()
        active_schemes = total_schemes
        recent_scraping = WebScrapingLog.objects.order_by('-started_at').first()
        
        # Recent schemes by newest ID
        recent_schemes = GovernmentScheme.objects.order_by('-id')[:10]
        
        # Get scraping logs
        scraping_logs = WebScrapingLog.objects.order_by('-started_at')[:10]
        
        context = {
            'admin_user': admin_user,
            'total_schemes': total_schemes,
            'active_schemes': active_schemes,
            'recent_scraping': recent_scraping,
            'recent_schemes': recent_schemes,
            'scraping_logs': scraping_logs,
        }
        
        return render(request, 'admin_panel/dashboard.html', context)
        
    except Exception as e:
        logger.error(f"Error in admin_dashboard: {e}")
        messages.error(request, 'An error occurred while loading the dashboard.')
        return redirect('admin_login')


@login_required
def manage_schemes(request):
    """
    Manage government schemes
    """
    try:
        admin_user = request.user.adminuser
        
        if not admin_user.can_manage_schemes:
            messages.error(request, 'You do not have permission to manage schemes.')
            return redirect('admin_dashboard')
        
        # Get search parameters
        search_query = request.GET.get('search', '')
        sector_filter = request.GET.get('sector', '')
        
        # Build filters
        schemes = GovernmentScheme.objects.all()
        
        if search_query:
            schemes = schemes.filter(
                Q(title__icontains=search_query) | 
                Q(description__icontains=search_query) |
                Q(department__icontains=search_query)
            )
        
        if sector_filter:
            try:
                schemes = schemes.filter(sector_id=int(sector_filter))
            except (TypeError, ValueError):
                pass
        
        # Pagination
        paginator = Paginator(schemes.order_by('-id'), 20)
        page_number = request.GET.get('page')
        page_obj = paginator.get_page(page_number)
        
        # Get sectors for filter
        sectors = Sector.objects.all().order_by('name')
        
        context = {
            'admin_user': admin_user,
            'page_obj': page_obj,
            'sectors': sectors,
            'search_query': search_query,
            'sector_filter': sector_filter,
            'status_filter': '',
        }
        
        return render(request, 'admin_panel/manage_schemes.html', context)
        
    except Exception as e:
        logger.error(f"Error in manage_schemes: {e}")
        messages.error(request, 'An error occurred while loading schemes.')
        return redirect('admin_dashboard')


@login_required
def add_scheme(request):
    """
    Add new government scheme
    """
    try:
        admin_user = request.user.adminuser
        
        if not admin_user.can_manage_schemes:
            messages.error(request, 'You do not have permission to manage schemes.')
            return redirect('admin_dashboard')
        
        if request.method == 'POST':
            try:
                # Create new scheme
                sector_id = request.POST.get('sector')
                sector_obj = None
                if sector_id:
                    try:
                        sector_obj = Sector.objects.get(id=int(sector_id))
                    except (Sector.DoesNotExist, ValueError, TypeError):
                        sector_obj = None

                scheme = GovernmentScheme.objects.create(
                    title=request.POST.get('title'),
                    description=request.POST.get('description'),
                    department=request.POST.get('department', ''),
                    eligibility_criteria=request.POST.get('eligibility_criteria', ''),
                    benefits=request.POST.get('benefits', ''),
                    application_link=request.POST.get('application_link'),
                    launch_date=request.POST.get('launch_date') or None,
                    last_date=request.POST.get('last_date') or None,
                    required_documents=request.POST.get('required_documents') or None,
                    sector=sector_obj
                )
                
                messages.success(request, f'Scheme "{scheme.title}" added successfully.')
                return redirect('manage_schemes')
                
            except Exception as e:
                logger.error(f"Error creating scheme: {e}")
                messages.error(request, f'Error creating scheme: {str(e)}')
        
        context = {
            'admin_user': admin_user,
            'sectors': Sector.objects.all().order_by('name'),
        }
        
        return render(request, 'admin_panel/add_scheme.html', context)
        
    except Exception as e:
        logger.error(f"Error in add_scheme: {e}")
        messages.error(request, 'An error occurred while loading the add scheme page.')
        return redirect('admin_dashboard')


@login_required
def edit_scheme(request, scheme_id):
    """
    Edit government scheme
    """
    try:
        admin_user = request.user.adminuser
        
        if not admin_user.can_manage_schemes:
            messages.error(request, 'You do not have permission to manage schemes.')
            return redirect('admin_dashboard')
        
        scheme = get_object_or_404(GovernmentScheme, id=scheme_id)
        
        if request.method == 'POST':
            try:
                # Update scheme
                scheme.title = request.POST.get('title')
                scheme.description = request.POST.get('description')
                # Sector FK
                sector_id = request.POST.get('sector')
                if sector_id:
                    try:
                        scheme.sector = Sector.objects.get(id=int(sector_id))
                    except (Sector.DoesNotExist, ValueError, TypeError):
                        pass
                scheme.department = request.POST.get('department', '')
                scheme.eligibility_criteria = request.POST.get('eligibility_criteria', '')
                scheme.benefits = request.POST.get('benefits', '')
                scheme.application_link = request.POST.get('application_link')
                scheme.launch_date = request.POST.get('launch_date')
                scheme.last_date = request.POST.get('last_date')
                scheme.required_documents = request.POST.get('required_documents')
                
                scheme.save()
                
                messages.success(request, f'Scheme "{scheme.title}" updated successfully.')
                return redirect('manage_schemes')
                
            except Exception as e:
                logger.error(f"Error updating scheme: {e}")
                messages.error(request, f'Error updating scheme: {str(e)}')
        
        context = {
            'admin_user': admin_user,
            'scheme': scheme,
            'sectors': Sector.objects.all().order_by('name'),
        }
        
        return render(request, 'admin_panel/edit_scheme.html', context)
        
    except Exception as e:
        logger.error(f"Error in edit_scheme: {e}")
        messages.error(request, 'An error occurred while loading the edit scheme page.')
        return redirect('admin_dashboard')


@login_required
def delete_scheme(request, scheme_id):
    """
    Delete government scheme
    """
    try:
        admin_user = request.user.adminuser
        
        if not admin_user.can_manage_schemes:
            messages.error(request, 'You do not have permission to manage schemes.')
            return redirect('admin_dashboard')
        
        scheme = get_object_or_404(GovernmentScheme, id=scheme_id)
        scheme_title = scheme.title
        scheme.delete()
        
        messages.success(request, f'Scheme "{scheme_title}" deleted successfully.')
        return redirect('manage_schemes')
        
    except Exception as e:
        logger.error(f"Error in delete_scheme: {e}")
        messages.error(request, 'An error occurred while deleting the scheme.')
        return redirect('admin_dashboard')


@login_required
def run_scraping(request):
    """
    Run web scraping
    """
    try:
        admin_user = request.user.adminuser
        
        if not admin_user.can_scrape:
            messages.error(request, 'You do not have permission to run scraping.')
            return redirect('admin_dashboard')
        
        if request.method == 'POST':
            try:
                # Run scraping
                result = scraper.run_full_scraping()
                
                messages.success(request, f'Scraping completed successfully. Added: {result["added_to_db"]}, Updated: {result["updated_in_db"]}')
                return redirect('admin_dashboard')
                
            except Exception as e:
                logger.error(f"Error running scraping: {e}")
                messages.error(request, f'Error running scraping: {str(e)}')
        
        return redirect('admin_dashboard')
        
    except Exception as e:
        logger.error(f"Error in run_scraping: {e}")
        messages.error(request, 'An error occurred while running scraping.')
        return redirect('admin_dashboard')


@login_required
def run_live_scraping(request):
    """
    Run Playwright live scraping (visible browser) for MyScheme and save to DB
    """
    try:
        admin_user = request.user.adminuser
        if not admin_user.can_scrape:
            messages.error(request, 'You do not have permission to run scraping.')
            return redirect('admin_dashboard')

        if request.method == 'POST':
            try:
                # Visible browser for live demo
                result = scraper.run_live_scraping(max_schemes=20, headless=False)
                added = result.get('added_to_db', 0)
                updated = result.get('updated_in_db', 0)
                if result.get('error'):
                    messages.error(request, f"Live scraping encountered an error: {result.get('error')}")
                else:
                    messages.success(request, f'Live scraping completed. Added: {added}, Updated: {updated}')
                return redirect('admin_dashboard')
            except Exception as e:
                logger.error(f"Error running live scraping: {e}")
                messages.error(request, f'Error running live scraping: {str(e)}')
        return redirect('admin_dashboard')
    except Exception as e:
        logger.error(f"Error in run_live_scraping: {e}")
        messages.error(request, 'An error occurred while running live scraping.')
        return redirect('admin_dashboard')


@login_required
def scraping_logs(request):
    """
    View scraping logs
    """
    try:
        admin_user = request.user.adminuser
        
        if not admin_user.can_scrape:
            messages.error(request, 'You do not have permission to view scraping logs.')
            return redirect('admin_dashboard')
        
        # Get scraping logs
        logs = WebScrapingLog.objects.order_by('-started_at')
        
        # Pagination
        paginator = Paginator(logs, 20)
        page_number = request.GET.get('page')
        page_obj = paginator.get_page(page_number)
        
        context = {
            'admin_user': admin_user,
            'page_obj': page_obj,
        }
        
        return render(request, 'admin_panel/scraping_logs.html', context)
        
    except Exception as e:
        logger.error(f"Error in scraping_logs: {e}")
        messages.error(request, 'An error occurred while loading scraping logs.')
        return redirect('admin_dashboard')


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def api_scheme_stats(request):
    """
    API endpoint for scheme statistics
    """
    try:
        admin_user = request.user.adminuser
        
        # Get statistics (simplified; model doesn't have is_active/language)
        total_schemes = GovernmentScheme.objects.count()
        active_schemes = total_schemes
        inactive_schemes = 0

        # Sector-wise counts using FK
        sector_counts = {}
        for sector in Sector.objects.all():
            count = GovernmentScheme.objects.filter(sector=sector).count()
            if count > 0:
                sector_counts[sector.name] = count

        return Response({
            'success': True,
            'stats': {
                'total_schemes': total_schemes,
                'active_schemes': active_schemes,
                'inactive_schemes': inactive_schemes,
                'sector_counts': sector_counts,
            }
        })
        
    except Exception as e:
        logger.error(f"Error in api_scheme_stats: {e}")
        return Response({
            'success': False,
            'error': str(e)
        }, status=status.HTTP_500_INTERNAL_SERVER_ERROR)