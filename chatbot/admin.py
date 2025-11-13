# govt_voice_chatbot/chatbot/admin.py
from django.contrib import admin, messages
from django.urls import path
from django.shortcuts import redirect
from django.conf import settings
from .models import Sector, GovernmentScheme, ChatSession, ChatMessage, ScrapedData
from .web_scraper import scraper
import os
from .gemini_utils import generate_text_with_gemini # Import the helper function

@admin.register(Sector)
class SectorAdmin(admin.ModelAdmin):
    list_display = ('name', 'description') # Columns to show in the list view
    search_fields = ('name',) # Allow searching by name

@admin.register(GovernmentScheme)
class GovernmentSchemeAdmin(admin.ModelAdmin):
    list_display = ('title', 'sector', 'department', 'origin', 'launch_date', 'last_date') # Columns to show
    list_filter = ('sector', 'department', 'origin') # Allow filtering by sector, department, origin
    search_fields = ('title', 'description', 'eligibility_criteria', 'benefits', 'required_documents') # Allow searching these fields
    # Make fields editable in the form
    fieldsets = (
        (None, {
            'fields': ('title', 'sector', 'department')
        }),
        ('Details', {
            'fields': (
                'description',
                'eligibility_criteria',
                'benefits',
                'application_link',
                'required_documents' # Added here
            )
        }),
        ('Dates', {
            'fields': ('launch_date', 'last_date')
        }),
    )

    # Use a custom changelist template to add toolbar buttons
    change_list_template = 'admin/chatbot/governmentscheme/change_list.html'

    # --- ADD ADMIN ACTION ---
    actions = [
        'generate_description_action',
        'generate_eligibility_action',
        'generate_benefits_action',
        'generate_documents_action',
        'run_scraping_action',
        'run_live_scraping_action'
    ]

    @admin.action(description='Generate Description with AI')
    def generate_description_action(self, request, queryset):
        updated_count = 0
        for scheme in queryset:
            if not scheme.title:
                messages.warning(request, f"Scheme ID {scheme.id} skipped: Title is missing.")
                continue

            prompt = f"Generate a detailed description for a government scheme titled '{scheme.title}'. Focus on its purpose and target audience."
            generated_text = generate_text_with_gemini(prompt)

            if generated_text and not generated_text.startswith("Error:"):
                scheme.description = generated_text
                scheme.save()
                updated_count += 1
            else:
                messages.error(request, f"Failed to generate description for '{scheme.title}': {generated_text}")

        if updated_count > 0:
            messages.success(request, f'Successfully generated descriptions for {updated_count} scheme(s).')

    @admin.action(description='Generate Eligibility with AI')
    def generate_eligibility_action(self, request, queryset):
        updated_count = 0
        for scheme in queryset:
            prompt = f"Generate eligibility criteria for a government scheme titled '{scheme.title}'. List the key requirements."
            generated_text = generate_text_with_gemini(prompt)
            if generated_text and not generated_text.startswith("Error:"):
                scheme.eligibility_criteria = generated_text # Map to correct field
                scheme.save()
                updated_count += 1
            else:
                messages.error(request, f"Failed to generate eligibility for '{scheme.title}': {generated_text}")
        if updated_count > 0: messages.success(request, f'Generated eligibility for {updated_count} scheme(s).')

    @admin.action(description='Generate Benefits with AI')
    def generate_benefits_action(self, request, queryset):
        updated_count = 0
        for scheme in queryset:
            prompt = f"Generate a list of benefits for a government scheme titled '{scheme.title}'."
            generated_text = generate_text_with_gemini(prompt)
            if generated_text and not generated_text.startswith("Error:"):
                scheme.benefits = generated_text
                scheme.save()
                updated_count += 1
            else:
                messages.error(request, f"Failed to generate benefits for '{scheme.title}': {generated_text}")
        if updated_count > 0: messages.success(request, f'Generated benefits for {updated_count} scheme(s).')

    @admin.action(description='Generate Required Documents with AI')
    def generate_documents_action(self, request, queryset):
        updated_count = 0
        for scheme in queryset:
            prompt = f"Generate a list of likely required documents for applying to a government scheme titled '{scheme.title}'. List one document per line."
            generated_text = generate_text_with_gemini(prompt)
            if generated_text and not generated_text.startswith("Error:"):
                scheme.required_documents = generated_text
                scheme.save()
                updated_count += 1
            else:
                messages.error(request, f"Failed to generate documents for '{scheme.title}': {generated_text}")
        if updated_count > 0: messages.success(request, f'Generated document lists for {updated_count} scheme(s).')
    # --- END ADMIN ACTION ---

    @admin.action(description='Run Autoscraping (Headless)')
    def run_scraping_action(self, request, queryset):  # queryset ignored
        try:
            result = scraper.run_full_scraping()
            messages.success(
                request,
                f"Scraping completed. Added: {result.get('added_to_db',0)}, Updated: {result.get('updated_in_db',0)}"
            )
        except Exception as e:
            messages.error(request, f"Error running scraping: {e}")

    @admin.action(description='Run Live Scraping (Playwright, visible browser)')
    def run_live_scraping_action(self, request, queryset):  # queryset ignored
        try:
            result = scraper.run_live_scraping(max_schemes=20, headless=False)
            if result.get('error'):
                messages.error(request, f"Live scraping encountered an error: {result.get('error')}")
            else:
                messages.success(
                    request,
                    f"Live scraping completed. Added: {result.get('added_to_db',0)}, Updated: {result.get('updated_in_db',0)}"
                )
        except Exception as e:
            messages.error(request, f"Error running live scraping: {e}")

    # --- Custom admin URLs for toolbar buttons ---
    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path('run-autoscrape/', self.admin_site.admin_view(self.run_autoscrape_view), name='governmentscheme_run_autoscrape'),
            path('run-live-scrape/', self.admin_site.admin_view(self.run_live_scrape_view), name='governmentscheme_run_live_scrape'),
        ]
        return custom_urls + urls

    def run_autoscrape_view(self, request):
        try:
            result = scraper.run_full_scraping()
            messages.success(request, f"Scraping completed. Added: {result.get('added_to_db',0)}, Updated: {result.get('updated_in_db',0)}")
        except Exception as e:
            messages.error(request, f"Error running scraping: {e}")
        return redirect('admin:chatbot_governmentscheme_changelist')

    def run_live_scrape_view(self, request):
        try:
            result = scraper.run_live_scraping(max_schemes=20, headless=False)
            if result.get('error'):
                messages.error(request, f"Live scraping encountered an error: {result.get('error')}")
            else:
                messages.success(request, f"Live scraping completed. Added: {result.get('added_to_db',0)}, Updated: {result.get('updated_in_db',0)}")
        except Exception as e:
            messages.error(request, f"Error running live scraping: {e}")
        return redirect('admin:chatbot_governmentscheme_changelist')


# Optional: Register other models if you want to view/manage them
@admin.register(ChatSession)
class ChatSessionAdmin(admin.ModelAdmin):
    list_display = ('session_id', 'language', 'created_at', 'last_activity', 'is_active')
    list_filter = ('language', 'is_active')
    search_fields = ('session_id',)
    readonly_fields = ('created_at', 'last_activity') # Make timestamps read-only

@admin.register(ChatMessage)
class ChatMessageAdmin(admin.ModelAdmin):
    list_display = ('session', 'message_type', 'language', 'timestamp', 'text_content_short')
    list_filter = ('message_type', 'language', 'timestamp') # Added timestamp filter
    search_fields = ('text_content',)
    readonly_fields = ('session', 'timestamp') # Make some fields read-only

    def text_content_short(self, obj):
        # Shorten text for display in the list view
        limit = 75
        return (obj.text_content[:limit] + '...') if len(obj.text_content) > limit else obj.text_content
    text_content_short.short_description = 'Content Preview' # Set column header name

@admin.register(ScrapedData)
class ScrapedDataAdmin(admin.ModelAdmin):
    change_list_template = 'admin/chatbot/scrapeddata/change_list.html'

    def changelist_view(self, request, extra_context=None):
        # Query latest scraped entries from DB
        qs = GovernmentScheme.objects.filter(origin='scraped').order_by('-id')[:200]

        # Define columns to show
        headers = [
            'title', 'department', 'sector', 'government_level', 'state',
            'language', 'application_link', 'launch_date', 'last_date', 'description'
        ]

        rows = []
        for obj in qs:
            rows.append([
                obj.title,
                obj.department or '',
                getattr(obj.sector, 'name', '') if hasattr(obj, 'sector') else '',
                getattr(obj, 'government_level', ''),
                getattr(obj, 'state', ''),
                getattr(obj, 'language', 'en'),
                obj.application_link or '',
                obj.launch_date.isoformat() if getattr(obj, 'launch_date', None) else '',
                obj.last_date.isoformat() if getattr(obj, 'last_date', None) else '',
                (obj.description or '')[:300]
            ])

        context = {
            'title': 'Scraped Data',
            'headers': headers,
            'rows': rows,
            'total_records': qs.count(),
        }

        extra_context = extra_context or {}
        extra_context.update(context)
        return super().changelist_view(request, extra_context=extra_context)