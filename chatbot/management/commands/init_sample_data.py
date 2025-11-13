"""
Management command to initialize sample government schemes data
"""

from django.core.management.base import BaseCommand
# Import both GovernmentScheme and Sector models
from chatbot.models import GovernmentScheme, Sector 
from datetime import date
import logging

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = 'Initialize sample government schemes data'

    def handle(self, *args, **options):
        self.stdout.write('Initializing sample government schemes data...')
        
        # --- STEP 1: DEFINE AND CREATE SECTOR MODELS ---
        sector_names = {
            'agriculture': 'Agriculture',
            'health': 'Health',
            'social_welfare': 'Social Welfare',
            'employment': 'Employment',
            'urban_development': 'Urban Development'
        }
        
        # Dictionary to store created Sector objects (name -> object)
        sector_objects = {}
        
        self.stdout.write('\nCreating necessary Sector objects...')
        for key, name in sector_names.items():
            sector_obj, created = Sector.objects.get_or_create(
                name=name,
                defaults={'name': name} # Redundant but safe
            )
            sector_objects[key] = sector_obj
            if created:
                self.stdout.write(f'  Created Sector: {name}')

        self.stdout.write('Sector creation complete.')

        # --- STEP 2: CLEANED SAMPLE DATA WITH SECTOR OBJECTS ---
        
        sample_schemes = [
            {
                'title': 'Pradhan Mantri Kisan Samman Nidhi (PM-KISAN)',
                'description': 'PM-KISAN is a Central Sector Scheme providing Rs.6000/- per year to farmer families.',
                # 🛠️ FIX: Use the Sector object reference instead of a string
                'sector': sector_objects['agriculture'], 
                'department': 'Department of Agriculture, Cooperation and Farmers Welfare',
                'eligibility_criteria': 'All landholding farmer families with cultivable land in their names',
                'benefits': 'Rs.6000/- per year in three equal installments of Rs.2000/- each',
                'application_link': 'https://pmkisan.gov.in/',
                'launch_date': date(2019, 2, 1),
                'last_date': None,
            },
            {
                'title': 'Ayushman Bharat Pradhan Mantri Jan Arogya Yojana (AB-PMJAY)',
                'description': 'AB-PMJAY is the largest health assurance scheme in the world.',
                'sector': sector_objects['health'],
                'department': 'Department of Health and Family Welfare',
                'eligibility_criteria': 'Families identified as per SECC database, having deprivation criteria',
                'benefits': 'Health cover of Rs. 5 lakhs per family per year for secondary and tertiary care hospitalization',
                'application_link': 'https://pmjay.gov.in/',
                'launch_date': date(2018, 9, 23),
                'last_date': None,
            },
            {
                'title': 'Pradhan Mantri Jan Dhan Yojana (PMJDY)',
                'description': 'PMJDY is a National Mission for Financial Inclusion.',
                'sector': sector_objects['social_welfare'],
                'department': 'Department of Financial Services',
                'eligibility_criteria': 'All unbanked households in the country',
                'benefits': 'Zero balance savings account, RuPay debit card, accident insurance cover of Rs.1 lakh',
                'application_link': 'https://pmjdy.gov.in/',
                'launch_date': date(2014, 8, 28),
                'last_date': None,
            },
            {
                'title': 'Pradhan Mantri Mudra Yojana (PMMY)',
                'description': 'PMMY provides loans up to 10 lakh to the non-corporate, non-farm small/micro enterprises.',
                'sector': sector_objects['employment'],
                'department': 'Department of Financial Services',
                'eligibility_criteria': 'Non-corporate, non-farm small/micro enterprises',
                'benefits': 'Loans up to Rs.10 lakh',
                'application_link': 'https://mudra.org.in/',
                'launch_date': date(2015, 4, 8),
                'last_date': None,
            },
            {
                'title': 'Pradhan Mantri Awas Yojana (PMAY)',
                'description': 'PMAY is a flagship mission for urban affordable housing.',
                'sector': sector_objects['urban_development'],
                'department': 'Ministry of Housing and Urban Affairs',
                'eligibility_criteria': 'EWS/LIG/MIG families as per income criteria',
                'benefits': 'Central assistance of Rs.1.5 lakh to Rs.2.67 lakh for construction of house',
                'application_link': 'https://pmaymis.gov.in/',
                'launch_date': date(2015, 6, 25),
                'last_date': None,
            }
        ]
        
        # --- STEP 3: CREATE SCHEMES ---
        
        created_count = 0
        updated_count = 0
        
        self.stdout.write('\nCreating Government Scheme objects...')
        for scheme_data in sample_schemes:
            try:
                # Use title and the Sector object for the lookup/creation
                scheme, created = GovernmentScheme.objects.get_or_create(
                    title=scheme_data['title'],
                    sector=scheme_data['sector'], # Lookup by title AND sector object
                    defaults=scheme_data
                )
                
                if created:
                    created_count += 1
                    self.stdout.write(f'  Created: {scheme.title}')
                else:
                    # Update existing scheme
                    for key, value in scheme_data.items():
                        if hasattr(scheme, key): 
                            setattr(scheme, key, value)
                    scheme.save()
                    updated_count += 1
                    self.stdout.write(f'  Updated: {scheme.title}')
                    
            except Exception as e:
                self.stderr.write(f'Error processing {scheme_data["title"]}: {e}')
        
        self.stdout.write(
            self.style.SUCCESS(
                f'\nSuccessfully processed {len(sample_schemes)} schemes. '
                f'Created: {created_count}, Updated: {updated_count}'
            )
        )
        
        # Display summary
        total_schemes = GovernmentScheme.objects.count()
        self.stdout.write(f'Total schemes in database (including old entries): {total_schemes}')
        
        self.stdout.write(
            self.style.SUCCESS('Sample data initialization completed successfully!')
        )