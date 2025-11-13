"""
Web scraping module for government portals
Fetches scheme information from various government websites
"""

import os
import sys


import requests
from bs4 import BeautifulSoup
import time
import logging
from datetime import datetime, date
from urllib.parse import urljoin, urlparse
import re
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from webdriver_manager.chrome import ChromeDriverManager
from selenium.webdriver.chrome.service import Service
import json
import csv
from typing import List, Dict, Optional
from django.utils import timezone
from django.conf import settings
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
import asyncio

try:
    # Lazy import; only used when live scraping is requested
    from playwright.async_api import async_playwright  # type: ignore
except ImportError:
    async_playwright = None  # type: ignore
    print("Playwright not installed. `run_live_scraping` will not be available.")


# --- 🛠️ FIX 2: Corrected relative import to absolute ---
from chatbot.models import GovernmentScheme, WebScrapingLog, Sector

logger = logging.getLogger(__name__)


class GovernmentPortalScraper:
    """Scraper for government portals"""
    
    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36'
        })
        self.driver = None
        # Add retry/backoff for transient failures and rate limits
        retry = Retry(
            total=3,
            connect=3,
            read=3,
            backoff_factor=1,
            status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods=["HEAD", "GET", "OPTIONS"]
        )
        adapter = HTTPAdapter(max_retries=retry)
        self.session.mount("http://", adapter)
        self.session.mount("https://", adapter)
        # Defer Selenium setup until actually needed
    
    def _setup_selenium(self):
        """Setup Selenium WebDriver"""
        try:
            chrome_options = Options()
            chrome_options.add_argument('--headless')
            chrome_options.add_argument('--no-sandbox')
            chrome_options.add_argument('--disable-dev-shm-usage')
            chrome_options.add_argument('--disable-gpu')
            chrome_options.add_argument('--window-size=1920,1080')
            
            service = Service(ChromeDriverManager().install())
            self.driver = webdriver.Chrome(service=service, options=chrome_options)
            logger.info("Selenium WebDriver initialized successfully")
        except Exception as e:
            logger.error(f"Failed to initialize Selenium WebDriver: {e}")
            self.driver = None
    
    def __del__(self):
        """Cleanup WebDriver"""
        try:
            if getattr(self, 'driver', None):
                try:
                    self.driver.quit()
                except Exception as e:
                    logger.debug('Exception while quitting Selenium driver in __del__: %s', e)
        except Exception:
            pass
    
    def _is_non_scheme(self, title: Optional[str], url: Optional[str]) -> bool:
        """Return True if the candidate looks like a non-scheme (FAQ/Help/Contact/About/etc.)."""
        t = (title or '').strip().lower()
        u = (url or '').strip().lower()
        banned_tokens = [
            'faq', 'faqs', 'help', 'support', 'contact', 'about', 'privacy', 'terms', 'disclaimer', 'feedback'
        ]
        if any(tok in t for tok in banned_tokens):
            return True
        if any(tok in u for tok in banned_tokens):
            return True
        if 'myscheme.gov.in' in u and '/schemes/' not in u:
            return True
        return False
    
    def scrape_india_gov_in(self) -> List[Dict]:
        """Scrape schemes from india.gov.in"""
        schemes = []
        log_entry = WebScrapingLog(
            source_url="https://www.india.gov.in/",
            source_name="India.gov.in",
            status="started",
            started_at=timezone.now()
        )
        
        try:
            url = "https://www.india.gov.in/my-government/schemes"
            try:
                response = self.session.get(url, timeout=30)
                response.raise_for_status()
            except Exception:
                url = "https://www.india.gov.in/schemes"
                response = self.session.get(url, timeout=30)
                response.raise_for_status()
            
            soup = BeautifulSoup(response.content, 'html.parser')
            scheme_links = soup.find_all('a', href=True)
            
            for link in scheme_links[:20]:  # Limit to first 20 schemes
                try:
                    href = link.get('href')
                    if not href or 'scheme' not in href.lower():
                        continue
                    
                    scheme_url = urljoin(url, href)
                    scheme_data = self._scrape_scheme_page(scheme_url)
                    if scheme_data:
                        schemes.append(scheme_data)
                        time.sleep(1)  # Be respectful
                        
                except Exception as e:
                    logger.error(f"Error scraping scheme link {href}: {e}")
                    continue
            
            log_entry.status = "success"
            log_entry.schemes_found = len(schemes)
            
        except Exception as e:
            logger.error(f"Error scraping india.gov.in: {e}")
            log_entry.status = "failed"
            log_entry.error_message = str(e)
        
        finally:
            log_entry.completed_at = timezone.now()
            log_entry.duration_seconds = int((log_entry.completed_at - log_entry.started_at).total_seconds())
            log_entry.save()
        
        return schemes

    def scrape_myscheme_portal(self) -> List[Dict]:
        """Scrape schemes from MyScheme portal using JSON API if available, else HTML fallback"""
        schemes: List[Dict] = []
        log_entry = WebScrapingLog(
            source_url="https://www.myscheme.gov.in",
            source_name="MyScheme",
            status="started",
            started_at=timezone.now()
        )
        try:
            api_candidates = [
                "https://www.myscheme.gov.in/api/v2/search?q=&page=1&limit=50",
                "https://www.myscheme.gov.in/api/search?q=&page=1&limit=50",
            ]
            response_json = None
            for api_url in api_candidates:
                try:
                    resp = self.session.get(api_url, timeout=30)
                    if resp.status_code == 200 and 'application/json' in resp.headers.get('Content-Type', ''):
                        response_json = resp.json()
                        break
                except Exception:
                    continue

            if response_json:
                items = []
                if isinstance(response_json, dict):
                    items = response_json.get('results') or response_json.get('data') or response_json.get('items') or []
                elif isinstance(response_json, list):
                    items = response_json

                for item in items:
                    try:
                        title = item.get('title') or item.get('name') or ''
                        description = (item.get('description') or item.get('shortDesc') or item.get('short_description') or '').strip()
                        if not title or not description:
                            continue
                        dept = item.get('ministry') or item.get('department') or 'Various Departments'
                        link = item.get('url') or item.get('schemeURL') or item.get('link')
                        if self._is_non_scheme(title, link):
                            continue
                        scheme_data = {
                            'title': title.strip(),
                            'description': description,
                            'department': dept,
                            'application_link': link,
                            'eligibility_criteria': item.get('eligibility') or '',
                            'benefits': item.get('benefits') or '',
                            'launch_date': None,
                        }
                        schemes.append(scheme_data)
                    except Exception:
                        continue
            else:
                try:
                    html_url = "https://www.myscheme.gov.in/"
                    resp = self.session.get(html_url, timeout=30)
                    resp.raise_for_status()
                    soup = BeautifulSoup(resp.content, 'html.parser')
                    for a in soup.find_all('a', href=True)[:50]:
                        href = a['href']
                        text = a.get_text(strip=True)
                        if not text or len(text) < 5:
                            continue
                        full_url = urljoin(html_url, href)
                        if self._is_non_scheme(text, full_url):
                            continue
                        scheme_data = self._scrape_scheme_page(full_url) or {
                            'title': text,
                            'description': text,
                            'source_url': full_url,
                        }
                        schemes.append(scheme_data)
                except Exception as e:
                    logger.error(f"MyScheme HTML fallback failed: {e}")

            log_entry.status = "success"
            log_entry.schemes_found = len(schemes)
            
        except Exception as e:
            logger.error(f"Error scraping MyScheme: {e}")
            log_entry.status = "failed"
            log_entry.error_message = str(e)
            
        finally:
            log_entry.completed_at = timezone.now()
            log_entry.duration_seconds = int((log_entry.completed_at - log_entry.started_at).total_seconds())
            log_entry.save()
        return schemes
    
    def scrape_state_government_sites(self) -> List[Dict]:
        """Scrape schemes from state government websites"""
        schemes = []
        state_portals = [
            {
                'name': 'Karnataka Government',
                'url': 'https://karnataka.gov.in/',
                'schemes_path': '/english/schemes'
            }
        ]
        
        for portal in state_portals:
            try:
                portal_schemes = self._scrape_state_portal(portal)
                schemes.extend(portal_schemes)
            except Exception as e:
                logger.error(f"Error scraping {portal['name']}: {e}")
                continue
        
        return schemes
    
    def _scrape_state_portal(self, portal: Dict) -> List[Dict]:
        """Scrape schemes from a specific state portal"""
        schemes = []
        try:
            schemes_url = urljoin(portal['url'], portal['schemes_path'])
            response = self.session.get(schemes_url, timeout=30)
            response.raise_for_status()
            soup = BeautifulSoup(response.content, 'html.parser')
            scheme_elements = soup.find_all(['a', 'div'], class_=re.compile(r'scheme|program|yojana', re.I))
            
            for element in scheme_elements[:10]:  # Limit per state
                try:
                    if element.name == 'a' and element.get('href'):
                        scheme_url = urljoin(schemes_url, element.get('href'))
                        scheme_data = self._scrape_scheme_page(scheme_url)
                        if scheme_data:
                            scheme_data['state'] = portal['name'].replace(' Government', '')
                            schemes.append(scheme_data)
                    elif element.name == 'div':
                        title = element.find(['h1', 'h2', 'h3', 'h4', 'h5', 'h6'])
                        if title:
                            scheme_data = {
                                'title': title.get_text().strip(),
                                'description': element.get_text().strip()[:500],
                                'source_url': schemes_url,
                                'state': portal['name'].replace(' Government', ''),
                                'government_level': 'state',
                                'ministry': 'State Government',
                                'department': 'Various Departments',
                                'sector': 'other',
                                'language': 'en'
                            }
                            schemes.append(scheme_data)
                    time.sleep(0.5)
                except Exception as e:
                    logger.error(f"Error processing scheme element: {e}")
                    continue
        except Exception as e:
            logger.error(f"Error scraping state portal {portal['name']}: {e}")
        
        return schemes
    
    def _scrape_scheme_page(self, url: str) -> Optional[Dict]:
        """Scrape individual scheme page"""
        try:
            response = self.session.get(url, timeout=30)
            response.raise_for_status()
            soup = BeautifulSoup(response.content, 'html.parser')
            
            title = self._extract_title(soup)
            description = self._extract_description(soup)
            
            if not title or not description:
                return None
            
            scheme_data = {
                'title': title,
                'description': description,
                'short_description': description[:300] + '...' if len(description) > 300 else description,
                'source_url': url,
                'government_level': 'central',
                'ministry': self._extract_ministry(soup),
                'department': self._extract_department(soup),
                'sector': self._categorize_scheme(title, description),
                'eligibility_criteria': self._extract_eligibility(soup),
                'benefits': self._extract_benefits(soup),
                'application_process': self._extract_application_process(soup),
                'launch_date': self._extract_launch_date(soup),
                'language': 'en',
                'keywords': self._extract_keywords(title, description),
                'search_tags': self._generate_search_tags(title, description),
                'is_active': True
            }
            return scheme_data
        except Exception as e:
            logger.error(f"Error scraping scheme page {url}: {e}")
            return None
    
    def _extract_title(self, soup: BeautifulSoup) -> str:
        title_selectors = ['h1', '.page-title', '.scheme-title', 'title', '.content-title']
        for selector in title_selectors:
            element = soup.select_one(selector)
            if element and element.get_text().strip():
                return element.get_text().strip()
        return ""
    
    def _extract_description(self, soup: BeautifulSoup) -> str:
        desc_selectors = ['.scheme-description', '.content-description', '.description', 'p', '.content']
        for selector in desc_selectors:
            elements = soup.select(selector)
            if elements:
                description = ' '.join([elem.get_text().strip() for elem in elements])
                if len(description) > 100:
                    return description
        return ""
    
    def _extract_ministry(self, soup: BeautifulSoup) -> str:
        ministry_keywords = ['ministry', 'department', 'ministry of']
        for keyword in ministry_keywords:
            elements = soup.find_all(text=re.compile(keyword, re.I))
            for element in elements:
                parent = element.parent
                if parent:
                    text = parent.get_text().strip()
                    if len(text) < 100:
                        return text
        return "Government of India"
    
    def _extract_department(self, soup: BeautifulSoup) -> str:
        dept_keywords = ['department', 'division', 'board', 'commission']
        for keyword in dept_keywords:
            elements = soup.find_all(text=re.compile(keyword, re.I))
            for element in elements:
                parent = element.parent
                if parent:
                    text = parent.get_text().strip()
                    if len(text) < 100:
                        return text
        return "Various Departments"
    
    def _categorize_scheme(self, title: str, description: str) -> str:
        text = (title + ' ' + description).lower()
        sector_keywords = {
            'agriculture': ['agriculture', 'farmer', 'crop', 'irrigation', 'soil', 'farming', 'kisan'],
            'health': ['health', 'medical', 'hospital', 'doctor', 'medicine', 'treatment', 'ayushman'],
            'education': ['education', 'school', 'college', 'student', 'scholarship', 'learning', 'skill'],
            'employment': ['employment', 'job', 'work', 'skill', 'training', 'employment', 'rogar'],
            'social_welfare': ['welfare', 'pension', 'widow', 'disabled', 'senior', 'social'],
            'rural_development': ['rural', 'village', 'gram', 'panchayat', 'rural development'],
            'women_empowerment': ['women', 'girl', 'female', 'empowerment', 'beti', 'mahila'],
            'youth_development': ['youth', 'young', 'student', 'youth development']
        }
        for sector, keywords in sector_keywords.items():
            if any(keyword in text for keyword in keywords):
                return sector
        return 'other'
    
    def _extract_eligibility(self, soup: BeautifulSoup) -> str:
        eligibility_keywords = ['eligibility', 'eligible', 'criteria', 'qualification', 'who can apply']
        for keyword in eligibility_keywords:
            elements = soup.find_all(text=re.compile(keyword, re.I))
            for element in elements:
                parent = element.parent
                if parent:
                    text = parent.get_text().strip()
                    if len(text) > 50 and len(text) < 1000:
                        return text
        return "Please check official website for eligibility criteria"
    
    def _extract_benefits(self, soup: BeautifulSoup) -> str:
        benefit_keywords = ['benefit', 'advantage', 'assistance', 'support', 'help', 'aid']
        for keyword in benefit_keywords:
            elements = soup.find_all(text=re.compile(keyword, re.I))
            for element in elements:
                parent = element.parent
                if parent:
                    text = parent.get_text().strip()
                    if len(text) > 50 and len(text) < 1000:
                        return text
        return "Please check official website for benefits details"
    
    def _extract_application_process(self, soup: BeautifulSoup) -> str:
        process_keywords = ['apply', 'application', 'process', 'procedure', 'how to apply']
        for keyword in process_keywords:
            elements = soup.find_all(text=re.compile(keyword, re.I))
            for element in elements:
                parent = element.parent
                if parent:
                    text = parent.get_text().strip()
                    if len(text) > 50 and len(text) < 1000:
                        return text
        return "Please visit official website for application process"
    
    def _extract_launch_date(self, soup: BeautifulSoup) -> Optional[date]:
        date_patterns = [
            r'\d{1,2}[/-]\d{1,2}[/-]\d{4}',
            r'\d{4}[/-]\d{1,2}[/-]\d{1,2}',
            r'\d{1,2}\s+\w+\s+\d{4}'
        ]
        for pattern in date_patterns:
            elements = soup.find_all(text=re.compile(pattern))
            for element in elements:
                try:
                    date_str = re.search(pattern, element).group()
                    # This is just a placeholder; proper date parsing is needed
                    return date.today()  
                except:
                    continue
        return None # Return None if no date is found
    
    def _extract_keywords(self, title: str, description: str) -> List[str]:
        text = (title + ' ' + description).lower()
        keywords = []
        scheme_keywords = ['scheme', 'program', 'yojana', 'initiative', 'policy', 'plan']
        for keyword in scheme_keywords:
            if keyword in text:
                keywords.append(keyword)
        sector_keywords = ['agriculture', 'health', 'education', 'employment', 'welfare', 'development']
        for keyword in sector_keywords:
            if keyword in text:
                keywords.append(keyword)
        return keywords[:10]
    
    def _generate_search_tags(self, title: str, description: str) -> List[str]:
        text = (title + ' ' + description).lower()
        tags = []
        if any(word in text for word in ['farmer', 'agriculture', 'crop']):
            tags.append('agriculture')
        if any(word in text for word in ['health', 'medical', 'hospital']):
            tags.append('health')
        if any(word in text for word in ['education', 'school', 'student']):
            tags.append('education')
        if any(word in text for word in ['job', 'employment', 'work']):
            tags.append('employment')
        if 'central' in text or 'national' in text:
            tags.append('central')
        if 'state' in text:
            tags.append('state')
        return tags
    
    def save_schemes_to_database(self, schemes: List[Dict]) -> Dict:
        """Save scraped schemes to the Django (PostgreSQL/SQLite) database."""
        added_count = 0
        updated_count = 0

        for scheme_data in schemes:
            try:
                # Ensure minimal required fields
                if 'source_url' in scheme_data and 'application_link' not in scheme_data:
                    scheme_data['application_link'] = scheme_data['source_url']
                if not scheme_data.get('title'):
                    scheme_data['title'] = (scheme_data.get('short_description') or 'Untitled Scheme').strip()[:255]

                # Trim overly long URL field if present
                app_link = scheme_data.get('application_link')
                if app_link and isinstance(app_link, str) and len(app_link) > 200:
                    logger.debug(f"Trimming long application_link: {app_link[:220]}...")
                    scheme_data['application_link'] = app_link[:200]

                # Get a list of valid field names from the Django model
                valid_fields = [f.name for f in GovernmentScheme._meta.get_fields()]

                filtered_scheme_data: Dict = {}
                for key, value in scheme_data.items():
                    if key in valid_fields:
                        filtered_scheme_data[key] = value

                # Map/categorize sector and set ForeignKey
                try:
                    sector_key = self._categorize_scheme(scheme_data.get('title', ''), scheme_data.get('description', ''))
                    sector_name_map = {
                        'agriculture': 'Agriculture',
                        'health': 'Health',
                        'education': 'Education',
                        'employment': 'Employment and Skill Development',
                        'social_welfare': 'Social Welfare',
                        'women_empowerment': 'Women and Child Development',
                        'rural_development': 'Rural Development',
                        'youth_development': 'Youth Development',
                        'other': 'Other Schemes'
                    }
                    sector_name = sector_name_map.get(sector_key, 'Other Schemes')
                    sector_obj, _ = Sector.objects.get_or_create(name=sector_name)
                    if 'sector' in valid_fields:
                        filtered_scheme_data['sector'] = sector_obj
                except Exception as e:
                    logger.debug(f"Sector mapping failed: {e}")

                # Mark as scraped origin when applicable
                if 'origin' in valid_fields:
                    filtered_scheme_data['origin'] = 'scraped'

                # Try to find existing scheme (title + application_link)
                existing_scheme = None
                try:
                    existing_scheme = GovernmentScheme.objects.filter(
                        title__iexact=filtered_scheme_data.get('title', ''),
                        application_link=filtered_scheme_data.get('application_link')
                    ).first()
                except Exception:
                    existing_scheme = None

                if existing_scheme:
                    for key, value in filtered_scheme_data.items():
                        try:
                            setattr(existing_scheme, key, value)
                        except Exception:
                            continue
                    existing_scheme.save()
                    updated_count += 1
                else:
                    GovernmentScheme.objects.create(**filtered_scheme_data)
                    added_count += 1

            except Exception as e:
                logger.error(f"Error saving scheme {scheme_data.get('title', 'Unknown')}: {e}")
                logger.debug(f"Failed data: {scheme_data}")
                continue

        return {
            'added': added_count,
            'updated': updated_count,
            'total_processed': len(schemes)
        }

    async def _playwright_scrape_myscheme(self, max_schemes: int = 20, headless: bool = True) -> List[Dict]:
        """Scrape MyScheme using Playwright."""
        if async_playwright is None:
            raise RuntimeError("Playwright is not installed. Install with: pip install playwright && python -m playwright install")

        SEARCH_PAGE = "https://www.myscheme.gov.in/search?lang=en"
        CLICK_WAIT = 1.2
        SCROLL_PAUSE = 1.0

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=headless)
            context = await browser.new_context()
            page = await context.new_page()
            try:
                page.set_default_navigation_timeout(90000)
                page.set_default_timeout(20000)
            except Exception:
                pass
            
            await page.goto(SEARCH_PAGE, wait_until="domcontentloaded")
            
            try:
                selectors = [
                    "button:has-text('Accept')",
                    "button:has-text('I Agree')",
                    "button#accept",
                    "[aria-label*='accept' i]",
                    "[id*='accept' i]",
                ]
                for sel in selectors:
                    btn = page.locator(sel)
                    if await btn.count() > 0:
                        await btn.first.click()
                        await asyncio.sleep(0.5)
                        break
            except Exception:
                pass
            
            try:
                await page.wait_for_selector("a.scheme-card, a[href*='/schemes/']", timeout=20000)
            except Exception:
                logger.info("Playwright: no scheme cards appeared, proceeding with fallback selectors")

            prev_height = 0
            for _ in range(20):
                await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                await asyncio.sleep(SCROLL_PAUSE)
                new_height = await page.evaluate("document.body.scrollHeight")
                if new_height == prev_height:
                    break
                prev_height = new_height

            links_css = []
            try:
                links_css = await page.locator("a.scheme-card").evaluate_all("els => els.map(e => e.href)")
            except Exception: pass
            
            links_fallback = []
            try:
                links_fallback = await page.locator("a[href*='/schemes/']").evaluate_all("els => els.map(e => e.href)")
            except Exception: pass

            links_more = []
            try:
                links_more = await page.locator("a[href^='/schemes/']").evaluate_all("els => els.map(e => e.href)")
            except Exception: pass

            links_any = []
            try:
                links_any = await page.evaluate("Array.from(document.querySelectorAll('a')).map(a=>new URL(a.getAttribute('href'), location.href).href).filter(h=>h && h.includes('/scheme'))")
            except Exception: pass

            links = list(dict.fromkeys([*(links_css or []), *(links_fallback or []), *(links_more or []), *(links_any or [])]))
            logger.info("Playwright: collected %d scheme links", len(links))
            if max_schemes:
                links = links[:max_schemes]

            out: List[Dict] = []

            if not links:
                logger.info("Playwright: no links found via href selectors; attempting click-through fallback")
                card_selector_candidates = [
                    "a.scheme-card",
                    "[data-testid*='scheme'] a",
                    "article a[href]",
                    "div[class*='card'] a[href]",
                ]
                clicked = 0
                for sel in card_selector_candidates:
                    cards = page.locator(sel)
                    try:
                        count = await cards.count()
                    except Exception:
                        count = 0
                    for i in range(min(count, max_schemes or 10)):
                        try:
                            with page.expect_navigation(wait_until="domcontentloaded", timeout=20000):
                                await cards.nth(i).click()
                            links.append(page.url)
                            clicked += 1
                            await page.go_back(wait_until="domcontentloaded")
                            await asyncio.sleep(0.5)
                        except Exception:
                            try:
                                await page.go_back(wait_until="domcontentloaded")
                            except Exception: pass
                        if max_schemes and clicked >= max_schemes:
                            break
                    if max_schemes and clicked >= max_schemes:
                        break
                links = list(dict.fromkeys(links))
                logger.info("Playwright: click-through collected %d links", len(links))

            for link in links:
                try:
                    await page.goto(link, wait_until="domcontentloaded")
                    try:
                        await page.wait_for_selector("h1, h2, .page-title, [data-testid='scheme-title']", timeout=10000)
                    except Exception as e:
                        logger.warning(f"Playwright: failed to wait for h1 selector on {link}: {e}")
                    
                    data = {"url": link}
                    # Title extraction with robust fallbacks
                    title_text = None
                    try:
                        title_text = (await page.locator("h1, h2, .page-title, [data-testid='scheme-title']").first.inner_text()).strip()
                    except Exception:
                        title_text = None
                    if not title_text:
                        try:
                            # Fallback to document.title
                            title_text = (await page.title()) or None
                            if title_text:
                                title_text = title_text.strip()
                        except Exception:
                            title_text = None
                    if not title_text:
                        try:
                            # Fallback to URL slug last segment
                            from urllib.parse import urlparse
                            path = urlparse(page.url).path.rstrip('/')
                            slug = path.split('/')[-1]
                            title_text = slug.replace('-', ' ').replace('_', ' ').strip() if slug else None
                        except Exception:
                            title_text = None
                    data["title"] = title_text
                    
                    try:
                        fields = await page.locator(".field-label").all_text_contents()
                        values = await page.locator(".field-value").all_text_contents()
                    except Exception: fields, values = [], []
                    
                    for k, v in zip(fields, values):
                        data[k.strip()] = v.strip()

                    canonical_url = None
                    try:
                        canonical_url = await page.evaluate('() => { const c=document.querySelector("link[rel=canonical]"); return c ? c.href : null; }')
                    except Exception: pass
                    if not canonical_url:
                        try:
                            canonical_url = await page.evaluate("() => { const a=[...document.querySelectorAll('a')].map(x=>x.href).find(h=>h && h.includes('/schemes/')); return a||null; }")
                        except Exception: pass

                    title = (data.get("title") or "").strip()
                    description = (
                        data.get("About the Scheme") or data.get("Description") or data.get("Overview") or ""
                    ).strip()
                    if not description:
                        try:
                            description = (await page.locator("main").inner_text()).strip()[:1200]
                        except Exception: description = ""
                    if not description:
                        description = " ".join([v for v in values[:4]])[:1000]

                    app_link = canonical_url or page.url or link
                    scheme = {
                        'title': title,
                        'description': description or title,
                        'short_description': (description or title)[:300] + '...' if len(description or title) > 300 else (description or title),
                        'application_link': app_link,
                        'department': (data.get("Implementing Agency") or data.get("Ministry") or "Various Departments"),
                        'eligibility_criteria': (data.get("Eligibility") or data.get("Who can Apply") or ""),
                        'benefits': (data.get("Benefits") or data.get("Key Benefits") or ""),
                        'launch_date': None,
                        'language': 'en',
                    }
                    if scheme['title']:
                        logger.debug(f"Playwright: prepared scheme '{scheme['title']}' -> {scheme['application_link']}")
                        out.append(scheme)
                    else:
                        logger.debug(f"Playwright: skipped incomplete scheme at {link}")
                except Exception as e:
                    logger.warning(f"Playwright retry failed for {link}: {e}")
                    continue
            logger.info(f"Playwright: prepared {len(out)} scheme payloads")
            return out

    def scrape_myscheme_playwright(self, max_schemes: int = 20, headless: bool = True) -> List[Dict]:
        """Synchronous wrapper to run Playwright scraping."""
        return asyncio.run(self._playwright_scrape_myscheme(max_schemes=max_schemes, headless=headless))

    def run_live_scraping(self, max_schemes: int = 20, headless: bool = True) -> Dict:
        """Run Playwright live scraping and save to DB with logging."""
        log_entry = WebScrapingLog(
            source_url="https://www.myscheme.gov.in/search?lang=en",
            source_name="MyScheme (Playwright)",
            status="started",
            started_at=timezone.now()
        )
        try:
            schemes = self.scrape_myscheme_playwright(max_schemes=max_schemes, headless=headless)
            if schemes is None:
                logger.warning("Playwright returned None for schemes; treating as empty list")
                schemes = []
            log_entry.schemes_found = len(schemes)
            save_result = self.save_schemes_to_database(schemes)
            log_entry.status = "success"
            log_entry.schemes_added = save_result.get('added', 0)
            log_entry.completed_at = timezone.now()
            log_entry.duration_seconds = int((log_entry.completed_at - log_entry.started_at).total_seconds())
            return {
                'total_scraped': len(schemes),
                'added_to_db': save_result.get('added', 0),
                'updated_in_db': save_result.get('updated', 0),
                'errors': len(schemes) - save_result.get('total_processed', 0)
            }
        except Exception as e:
            logger.error(f"Live scraping failed: {e}")
            log_entry.status = "failed"
            log_entry.error_message = str(e)
            log_entry.completed_at = timezone.now()
            return {
                'total_scraped': 0,
                'added_to_db': 0,
                'updated_in_db': 0,
                'errors': 1,
                'error': str(e)
            }
        finally:
            try:
                log_entry.save()
            except Exception:
                pass
    
    def run_full_scraping(self) -> Dict:
        """Run full scraping process"""
        logger.info("Starting full scraping process")
        
        all_schemes = []
        
        # Use implemented scrapers available in this file
        try:
            central_india = self.scrape_india_gov_in()
            all_schemes.extend(central_india)
            logger.info(f"Scraped {len(central_india)} schemes from india.gov.in")
        except Exception as e:
            logger.error(f"Error scraping india.gov.in: {e}")

        try:
            ms = self.scrape_myscheme_portal()
            all_schemes.extend(ms)
            logger.info(f"Scraped {len(ms)} schemes from MyScheme portal")
        except Exception as e:
            logger.error(f"Error scraping MyScheme portal: {e}")
        
        # Scrape Karnataka state only
        try:
            state_schemes = self.scrape_state_government_sites()
            all_schemes.extend(state_schemes)
            logger.info(f"Scraped {len(state_schemes)} schemes from Karnataka state portal")
        except Exception as e:
            logger.error(f"Error scraping Karnataka state portal: {e}")
        
        # Save to database
        save_result = self.save_schemes_to_database(all_schemes)
        
        logger.info(f"Scraping completed. Added: {save_result['added']}, Updated: {save_result['updated']}")
        
        return {
            'total_scraped': len(all_schemes),
            'added_to_db': save_result['added'],
            'updated_in_db': save_result['updated'],
            'errors': len(all_schemes) - save_result['total_processed']
        }


# Global scraper instance
scraper = GovernmentPortalScraper()

# 🛠️ --- REVISED MAIN EXECUTION BLOCK TO RUN STANDALONE ---
if __name__ == "__main__":
    
    # This script is designed to be run standalone to populate the Django DB
    
    print("Starting the standalone web scraper...")

    # --- This is the key change ---
    # Don't try to be a Django management command. 
    # Just initialize the scraper and call the function.
    
    scraper_instance = GovernmentPortalScraper()
    
    print("This scraper saves data to the Django (PostgreSQL/SQLite) database.")
    print("-" * 30)

    try:
        # You might need to set up Selenium first if the scraper uses it
        # scraper_instance._setup_selenium() # Uncomment if you want to use Selenium
        
        # Call the main scraping function
        result = scraper_instance.run_full_scraping() 
        
        print("\n--- Scraping Summary ---")
        print(f"Total Scraped: {result['total_scraped']}")
        print(f"Added to DB: {result['added_to_db']}")
        print(f"Updated in DB: {result['updated_in_db']}")
        print("------------------------")
    
    except Exception as e:
        print(f"An error occurred during scraping: {e}")
        logger.error(f"Standalone scraper failed: {e}")