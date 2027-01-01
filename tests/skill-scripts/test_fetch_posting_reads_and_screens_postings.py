"""fetch_posting.py and find_internships.py without the network: reading a posting's job data (JSON-LD), finding
the site that holds a posting's form (answers from a table of made-up sites), and screening made-up postings against
the made-up profile (tests/made-up-profile.json: an F-1 student on CPT, first year of a bachelor's degree, free from
June 10 to September 20, 2027, wanting software and data roles).

    python -m unittest discover -s tests/skill-scripts
"""
import datetime as dt
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True  # no __pycache__ in the skill folder
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'internship-application' / 'scripts'))
import fetch_posting as fp  # noqa: E402
import find_internships as fi  # noqa: E402

PROFILE = json.loads((ROOT / 'tests' / 'made-up-profile.json').read_text(encoding='utf-8'))
URL = 'https://careers.example.com/jobs/1234'


def job(title='Software Engineering Intern - Summer 2027', description='', **extra):
    """A made-up JobPosting as a page's JSON-LD holds it."""
    j = {'@type': 'JobPosting', 'title': title, 'description': description,
         'hiringOrganization': {'@type': 'Organization', 'name': 'Northwind Labs'},
         'jobLocation': {'@type': 'Place', 'address': {'@type': 'PostalAddress', 'addressLocality': 'Springfield',
                                                       'addressRegion': 'IL', 'addressCountry': 'US'}},
         'datePosted': '2026-11-02', 'validThrough': '2027-01-31T23:59:59'}
    j.update(extra)
    return j


def posting(description, title='Software Engineering Intern - Summer 2027'):
    return fp.from_json_ld(job(title, description), URL)


SUMMER = 'The internship runs June 15 to August 21, 2027. You will build data tools in Python and SQL.'


class ReadsJobData(unittest.TestCase):
    def test_reads_company_role_place_and_dates(self):
        p = posting('<p>Build <b>data tools</b>.</p><ul><li>Python</li><li>SQL</li></ul>')
        self.assertEqual(p['company'], 'Northwind Labs')
        self.assertEqual(p['role'], 'Software Engineering Intern - Summer 2027')
        self.assertIn('Springfield', p['location'])
        self.assertIn('2027-01-31', p['deadline'])
        self.assertEqual(p['posted'], '2026-11-02')

    def test_turns_the_description_into_markdown(self):
        p = posting('<p>Build <b>data tools</b>.</p><ul><li>Python</li><li>SQL</li></ul>')
        self.assertIn('data tools', p['description'])
        self.assertRegex(p['description'], r'(?m)^\s*[-*] Python')
        self.assertNotIn('<li>', p['description'])

    def test_pay_ranges(self):
        def pay(value):
            return fp.from_json_ld(job(baseSalary={'@type': 'MonetaryAmount', 'currency': 'USD', 'value': value}), URL)['pay']
        self.assertEqual(pay({'minValue': 20, 'maxValue': 25, 'unitText': 'HOUR'}), '$20 to $25 per hour')
        self.assertEqual(pay({'minValue': 20, 'maxValue': 20, 'unitText': 'HOUR'}), '$20 per hour')
        self.assertEqual(pay({'minValue': 20, 'unitText': 'HOUR'}), '$20 per hour')
        # A top of 0 means none was given (Paycom's job data), not "$20 to $0".
        self.assertEqual(pay({'minValue': 20, 'maxValue': 0, 'unitText': 'HOUR'}), '$20 per hour')
        self.assertEqual(pay({'minValue': '20', 'maxValue': '0.00', 'unitText': 'HOUR'}), '$20 per hour')
        self.assertEqual(pay({'value': 52000, 'unitText': 'YEAR'}), '$52,000 per year')

    def test_remote_postings_say_so(self):
        p = fp.from_json_ld(job(jobLocationType='TELECOMMUTE'), URL)
        self.assertIn('Remote', p['location'])

    def test_finds_the_job_posting_in_a_page(self):
        data = {'@context': 'https://schema.org', '@graph': [{'@type': 'WebSite', 'name': 'Northwind careers'}, job()]}
        body = f'<html><head><script type="application/ld+json">{json.dumps(data)}</script></head><body></body></html>'
        j = fp.json_ld_posting(body)
        self.assertIsNotNone(j)
        self.assertEqual(j.get('title'), 'Software Engineering Intern - Summer 2027')

    def test_company_falls_back_to_the_site(self):
        j = job()
        del j['hiringOrganization']
        p = fp.from_json_ld(j, 'https://www.northwind.example.com/jobs/1')
        self.assertTrue(p['company_from_url'])


class FakeAnswer:
    def __init__(self, url, data):
        self.url, self.data = url, data

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self.data

    def geturl(self):
        return self.url


class FakeSites:
    """Answers fetch_posting's requests from a table instead of the network: (address start, status, body, address
    after redirects or None). An address the table doesn't have answers 404."""

    def __init__(self, *answers):
        self.answers = answers
        self.errors = []  # closed after each test, or Python warns about them

    def error(self, url, code, data):
        e = urllib.error.HTTPError(url, code, 'error', {}, io.BytesIO(data))
        self.errors.append(e)
        return e

    def __call__(self, req, timeout=None):
        url = req.full_url
        for start, code, body, final in self.answers:
            if url.startswith(start):
                data = (body if isinstance(body, str) else json.dumps(body)).encode('utf-8')
                if code >= 400:
                    raise self.error(url, code, data)
                return FakeAnswer(final or url, data)
        raise self.error(url, 404, b'<html>Not found</html>')


def job_page(extra='', **j):
    return f'<html><head><script type="application/ld+json">{json.dumps(job(**j))}</script></head><body>{extra}</body></html>'


EIGHTFOLD = 'https://northwind.eightfold.ai'
EIGHTFOLD_JOB = f'{EIGHTFOLD}/careers/job/1234567'
DETAILS = f'{EIGHTFOLD}/api/pcsx/position_details?position_id=1234567'
JOB_DATA = f'{EIGHTFOLD}/api/apply/v2/jobs/1234567'
NOT_FOUND = {'status': 404, 'error': {'message': 'Position not found', 'body': ''}, 'data': {}}
OPEN = {'status': 200, 'error': {'message': '', 'body': ''},
        'data': {'id': 1234567, 'positionUserActions': {'applyAction': {'status': 'allowed'}}}}
# Northwind's own SuccessFactors-style site, where its Eightfold postings send applicants
INVITE = 'https://jobs.northwind.example.com/job-invite/7001&jobPipeline=Eightfold&lang=en_US'
SF_JOB = 'https://jobs.northwind.example.com/job/Springfield-Software-Engineering-Intern/5550001/'
SF_OPEN = ('<html><head><title>Software Engineering Intern Job Details | Northwind Labs</title></head>'
           '<body><span class="jobdescription"><p>Build data tools.</p></span></body></html>')
SF_GONE = ('<html><head><title>Software Engineering Intern Job Details | Northwind Labs</title></head>'
           '<body><p>This position is no longer accepting applications.</p></body></html>')
COMPANY_JOB = 'https://careers.northwind.example.com/us/en/job/4321/Software-Engineering-Intern'
ORACLE = 'https://northwind.fa.us2.oraclecloud.com'
ORACLE_JOB = f'{ORACLE}/hcmUI/CandidateExperience/en/sites/CX_1/job/4321'
APPLY_AT_ORACLE = ('<script>var phApp = {"job": {"jobId": "4321", "applyUrl": '
                   f'"{ORACLE}/hcmUI/CandidateExperience/en/sites/CX_1/jobs/preview/4321/easy-apply/email"}}}};</script>')
ORACLE_DATA = f'{ORACLE}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails'
ORACLE_SITE = (f'{ORACLE}/hcmUI/CandidateExperience/en/sites/CX_1/', 200, '<title>Northwind Labs Careers</title>', None)


UKG_BOARD = 'https://recruiting2.ultipro.com/NOR1000NORTH/JobBoard/11111111-2222-3333-4444-555555555555'
UKG_JOB = f'{UKG_BOARD}/OpportunityDetail?opportunityId=66666666-7777-8888-9999-000000000000'
UKG_GONE = '<html><body><h3 data-automation="opportunity-internal-only-message"></h3></body></html>'


def ukg_page(board='Northwind Labs Opportunities ', **extra):
    """A made-up UKG posting page: the posting as JSON inside the page's own script."""
    j = {'Title': 'Software Engineering Intern', 'Description': '<p>Build data tools.</p><ul><li>Python</li></ul>',
         'PostedDate': '2026-11-02T18:12:47.218Z', 'OpportunityIsClosed': False, 'PayRangeVisible': False,
         'PayRange': {'PayRangeMinimum': '20.00', 'PayRangeMaximum': '23.00'}, 'PayRangeCurrencyCode': 'USD',
         'Locations': [{'LocalizedName': None, 'LocalizedDescription': 'Main office', 'Address': {'City': 'Springfield', 'State': {'Code': 'IL'}}},
                       {'LocalizedName': 'Remote', 'Address': {'City': None, 'State': None}}]}
    j.update(extra)
    return (f'<html><body><script>var params = {{"jobBoardName":{json.dumps(board)}}};'
            f'var opportunity = new US.Opportunity.CandidateOpportunityDetail({json.dumps(j)});</script></body></html>')


class FakesSites(unittest.TestCase):
    def setUp(self):
        fp._oracle_sites.clear()
        p = mock.patch.object(fp, 'GAP_SECONDS', 0)  # no wait between requests to one site
        p.start()
        self.addCleanup(p.stop)

    def sites(self, *answers):
        fake = FakeSites(*answers)
        p = mock.patch('urllib.request.urlopen', fake)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(lambda: [e.close() for e in fake.errors])


class ReadsUkgPostings(FakesSites):
    def read(self, body, **kw):
        self.sites((UKG_JOB, 200, body, None))
        with tempfile.TemporaryDirectory() as out:
            return fp.fetch_item(1, UKG_JOB, out, None, None, set(), **kw)

    def test_reads_the_posting_and_where_to_apply(self):
        item, p = self.read(ukg_page())
        self.assertEqual((p['company'], p['role'], p['location'], p['posted']),
                         ('Northwind Labs', 'Software Engineering Intern', 'Springfield, IL; Remote', '2026-11-02'))
        self.assertIn('- Python', p['description'])
        self.assertEqual(item['apply_url'], UKG_JOB.replace('OpportunityDetail', 'OpportunityApply'))
        self.assertEqual(item['cover_letter'], 'optional')

    def test_gives_the_pay_only_when_the_site_shows_it(self):
        self.assertEqual(self.read(ukg_page())[1]['pay'], '')
        self.assertEqual(self.read(ukg_page(PayRangeVisible=True))[1]['pay'], '$20 to $23 per hour')

    def test_an_unavailable_posting_is_closed(self):
        for body in (UKG_GONE, ukg_page(OpportunityIsClosed=True)):
            self.assertIs(self.read(body)[0].get('closed'), True)

    def test_a_page_it_cannot_read_goes_to_the_browser(self):
        item, _ = self.read('<html><body>Something new</body></html>')
        self.assertIs(item['ok'], False)
        self.assertNotIn('closed', item)

    def test_a_job_board_name_that_names_no_company_gives_way_to_the_queues_name(self):
        for board in ('Career Opportunities', 'Current Openings', 'Job Listings', 'External Job Board'):
            self.assertEqual(self.read(ukg_page(board))[1]['company'], 'UKG employer', board)
        self.assertEqual(self.read(ukg_page('Career Opportunities'), note_company='Fabrikam')[1]['company'], 'Fabrikam')
        self.assertEqual(self.read(ukg_page('Contoso, L.P.'), note_company='Fabrikam')[1]['company'], 'Contoso')

    def test_reads_the_ids_from_ukg_links(self):
        for host in ('recruiting.ultipro.com', 'northwind.rec.pro.ukg.net'):
            site, ids = fp.parse(UKG_JOB.replace('recruiting2.ultipro.com', host).replace('OpportunityDetail', 'OpportunityApply') + '&source=list')
            self.assertEqual(site, 'ukg')
            self.assertEqual(ids['url'], UKG_JOB.replace('recruiting2.ultipro.com', host))
        self.assertEqual(fp.parse(UKG_BOARD), ('ukg', None))


ADP_COMPANY = '11111111-2222-3333-4444-555555555555'
ADP_JOB = f'https://workforcenow.adp.com/mascsr/default/mdf/recruitment/recruitment.html?cid={ADP_COMPANY}&jobId=9200000000001_2'
ADP_DATA = f'{fp.ADP_NOW}9200000000001_2?cid={ADP_COMPANY}'
ADP_EMPTY = {'postingInstructions': [], 'links': [], 'organizationalUnits': [], 'requisitionLocations': [], 'screeningRequirements': []}
MYJOBS = 'https://myjobs.adp.com/northwind/cx/job-details?reqId=5000000000001'


def adp_job(**extra):
    """A made-up posting as ADP Workforce Now's public data gives it. It never names the company."""
    return {'itemID': '9200000000001_2', 'requisitionTitle': 'Software Engineering Intern', 'postDate': '2026-12-03T23:49:00',
            'requisitionDescription': '<p>Build data tools.</p><ul><li>Python</li></ul>',
            'requisitionLocations': [{'address': {'cityName': 'Springfield', 'countrySubdivisionLevel1': {'codeValue': 'IL'}}, 'nameCode': {'shortName': ' Springfield, IL, US'}},
                                     {'address': {}, 'nameCode': {'shortName': ' Remote'}}],
            'payGradeRange': {'minimumRate': {'amountValue': 20.0, 'currencyCode': 'USD'}, 'maximumRate': {'amountValue': 24.5, 'currencyCode': 'USD'}},
            'customFieldGroup': {'codeFields': [{'nameCode': {'codeValue': 'SalaryType'}, 'shortName': 'Hourly'}]}, **extra}


class ReadsAdpPostings(FakesSites):
    def read(self, url, *answers, **kw):
        self.sites(*answers)
        with tempfile.TemporaryDirectory() as out:
            return fp.fetch_item(1, url, out, None, None, set(), **kw)

    def test_reads_a_workforce_now_posting(self):
        item, p = self.read(ADP_JOB, (ADP_DATA, 200, adp_job(), None), note_company='Northwind Labs')
        self.assertEqual((p['company'], p['role'], p['location'], p['pay'], p['posted']),
                         ('Northwind Labs', 'Software Engineering Intern', 'Springfield, IL; Remote', '$20 to $24.50 per hour', '2026-12-03'))
        self.assertIn('- Python', p['description'])
        self.assertIs(item['check_company'], True)

    def test_a_posting_with_no_pay_says_none(self):
        self.assertEqual(self.read(ADP_JOB, (ADP_DATA, 200, adp_job(payGradeRange={}), None))[1]['pay'], '')

    def test_a_posting_the_company_no_longer_lists_is_closed(self):
        self.assertIs(self.read(ADP_JOB, (ADP_DATA, 200, ADP_EMPTY, None))[0].get('closed'), True)

    def test_an_answer_it_does_not_know_goes_to_the_browser(self):
        # An unknown company (404), and data whose fields have changed: neither says the posting closed.
        for answers in ([], [(ADP_DATA, 200, {'title': 'Software Engineering Intern'}, None)]):
            item, _ = self.read(ADP_JOB, *answers)
            self.assertIs(item['ok'], False)
            self.assertNotIn('closed', item)

    def test_reads_a_myjobs_posting(self):
        def read(client, **extra):
            j = {'jobTitle': 'SWE Intern', 'publishedJobTitle': 'Software Engineering Intern', 'postingDate': '2026-11-02T06:06:30Z', 'jobDescription': '<p>Build data tools.</p>',
                 'requisitionLocations': [{'address': {'cityName': 'Springfield', 'countrySubdivisionLevel1': {'codeValue': 'IL'}, 'country': {'codeValue': 'USA', 'longName': 'United States'}}}], **extra}
            return self.read(MYJOBS, (f'{fp.ADP_MYJOBS}career-site/northwind', 200, {'orgoid': 'ORG1', 'clientName': client}, None),
                             (f'{fp.ADP_MYJOBS}job-requisitions/5000000000001', 200, {'jobRequisitions': [j]}, None))
        item, p = read('Northwind Labs, Inc.')
        self.assertEqual((p['company'], p['role'], p['location'], p['posted']), ('Northwind Labs', 'Software Engineering Intern', 'Springfield, IL', '2026-11-02'))
        self.assertNotIn('check_company', item)
        # A group's whole list of companies isn't a name: the site's own is used, to be checked.
        item, p = read('Contoso, Fabrikam, Northwind')
        self.assertEqual((p['company'], item['check_company']), ('Northwind', True))

    def test_a_myjobs_posting_it_cannot_find_goes_to_the_browser(self):
        item, _ = self.read(MYJOBS, (f'{fp.ADP_MYJOBS}career-site/northwind', 200, {'orgoid': 'ORG1', 'clientName': 'Northwind Labs'}, None),
                            (f'{fp.ADP_MYJOBS}job-requisitions/', 200, '<!DOCTYPE html><html></html>', None))
        self.assertIn('may have closed', item['error'])
        self.assertNotIn('closed', item)

    def test_reads_the_ids_from_adp_links(self):
        self.assertEqual(fp.parse(ADP_JOB)[1], {'cid': ADP_COMPANY, 'id': '9200000000001_2'})
        self.assertEqual(fp.parse(f'https://workforcenow.adp.com/job?cid={ADP_COMPANY}&jobId=560000'), ('adp', {'cid': ADP_COMPANY, 'id': '560000'}))
        self.assertEqual(fp.parse(MYJOBS), ('adp', {'site': 'northwind', 'id': '5000000000001'}))
        self.assertEqual(fp.parse('https://myjobs.adp.com/northwind/job/5000000000001'), ('adp', {'site': 'northwind', 'id': '5000000000001'}))
        self.assertEqual(fp.parse('https://myjobs.adp.com/northwind/cx/job-listing'), ('adp', None))

    def test_a_site_that_checks_for_robots_goes_to_the_browser(self):
        item, _ = self.read(URL, (URL, 200, '<html><head><script>window.awsWafCookieDomainList = [];</script></head></html>', None))
        self.assertIn('checks for robots', item['error'])
        self.assertNotIn('closed', item)


PAYCOR = 'https://recruitingbypaycor.com/career'
PAYCOR_IDS = 'clientId=' + 'a1' * 16 + '&id=' + 'b2' * 16
PAYCOR_JOB = f'{PAYCOR}/JobIntroduction.action?{PAYCOR_IDS}&source=list'
PAYCOR_FORM = f'{PAYCOR}/SubmitResume.action?{PAYCOR_IDS}&m=t'


def paycor_page(title='Northwind Labs - Careers', body='<p>Build data tools.</p><ul><li>Python</li></ul>'):
    """A made-up Paycor posting page, laid out in its table cells."""
    return (f'<html><head><title>{title}</title></head><body><table><tr><td id="gnewtonJobPosition"><b>Position:</b> Software '
            'Engineering Intern</td></tr><tr><td id="gnewtonJobLocationInfo">Springfield, IL<br>Remote</td></tr>'
            f'<tr><td id="gnewtonJobDescriptionText"><div>{body}</div></td></tr></table></body></html>')


def paycor_block(kind, label, box, required=False):
    star = '<span class="gnewtonStar"><img src="star.svg" alt="*"></span>' if required else ''
    return (f'<div class="gnewton{kind}LabelClass">{star}<label>{label}</label></div>\n<div class="gnewton{kind}InputClass"><div>{box}</div></div>')


PAYCOR_QUESTIONS = '<html><body><form>' + ''.join([
    paycor_block('Field', 'First Name', '<input type="text" name="first">', True),
    paycor_block('Field', 'Resume', '<input type="file" name="resume">', True),
    paycor_block('Field', 'Transcript', '<input type="file" name="extra">'),
    paycor_block('Question', 'Are you 18 or older?', '<input type="radio" name="q1" value="Yes"> Yes <input type="radio" name="q1" value="No"> No', True),
    paycor_block('Question', 'Highest level of education', '<select><option>Please select</option><option>High School</option><option>Some College</option></select>'),
    paycor_block('Question', 'Why Northwind?', '<textarea name="q3"></textarea>'),
]) + '</form></body></html>'


class ReadsPaycorPostings(FakesSites):
    def read(self, body, form=(200, PAYCOR_QUESTIONS), **kw):
        self.sites((f'{PAYCOR}/JobIntroduction.action?{PAYCOR_IDS}', 200, body, None), (PAYCOR_FORM, *form, None))
        with tempfile.TemporaryDirectory() as out:
            return fp.fetch_item(1, PAYCOR_JOB, out, None, None, set(), **kw)

    def test_reads_the_posting_and_where_to_apply(self):
        item, p = self.read(paycor_page())
        self.assertEqual((p['company'], p['role'], p['location']), ('Northwind Labs', 'Software Engineering Intern', 'Springfield, IL; Remote'))
        self.assertIn('- Python', p['description'])
        self.assertEqual(item['apply_url'], PAYCOR_FORM)  # the view that stays on the page
        self.assertEqual(item['cover_letter'], 'optional')

    def test_lists_the_forms_questions(self):
        questions = self.read(paycor_page())[1]['questions']
        self.assertEqual([(q['label'], q['required'], q['kind'], q['options']) for q in questions],
                         [('Transcript', False, 'file', []), ('Are you 18 or older?', True, 'choice', ['Yes', 'No']),
                          ('Highest level of education', False, 'choice', ['High School', 'Some College']),
                          ('Why Northwind?', False, 'text box', [])])

    def test_says_so_when_the_questions_cannot_be_read(self):
        for form in ((500, ''), (200, '<html><body><p>Voluntary self-identification</p><a>Continue</a></body></html>')):
            item, p = self.read(paycor_page(), form)
            self.assertIs(item['ok'], True)
            self.assertIn("couldn't be read", p['form_note'])

    def test_takes_the_queues_company_when_the_page_names_none(self):
        self.assertEqual(self.read(paycor_page(''))[1]['company'], 'Paycor employer')
        self.assertEqual(self.read(paycor_page('Career Opportunities'), note_company='Fabrikam')[1]['company'], 'Fabrikam')

    def test_a_posting_that_is_no_longer_active_is_closed(self):
        item, _ = self.read('<html><body><p>Sorry, this job is no longer active.</p></body></html>')
        self.assertIs(item.get('closed'), True)

    def test_a_page_it_cannot_read_goes_to_the_browser(self):
        item, _ = self.read('<html><body>Something new</body></html>')
        self.assertIs(item['ok'], False)
        self.assertNotIn('closed', item)

    def test_reads_the_ids_from_paycor_links(self):
        ids = {'client': 'a1' * 16, 'id': 'b2' * 16}
        self.assertEqual(fp.parse(PAYCOR_JOB), ('paycor', ids))
        self.assertEqual(fp.parse(PAYCOR_FORM), ('paycor', ids))
        self.assertEqual(fp.parse(f'{PAYCOR}/CareerHome.action?clientId=' + 'a1' * 16), ('paycor', None))


CORNERSTONE = 'https://northwind.csod.com/ux/ats/careersite/4'
CORNERSTONE_FORM = f'{CORNERSTONE}/requisition/123/application'
CORNERSTONE_PAGE = f'{CORNERSTONE}/home/requisition/123?c=northwind'


class ReadsCornerstonePostings(FakesSites):
    def read(self, body):
        self.sites((CORNERSTONE_PAGE, 200, body, None))
        with tempfile.TemporaryDirectory() as out:
            return fp.fetch_item(1, CORNERSTONE_FORM, out, None, None, set())

    def test_reads_the_posting_behind_a_link_to_its_form(self):
        j = {'@context': 'http://schema.org', '@type': 'JobPosting', 'DatePosted': '2026-11-02T00:00:00', 'Title': 'Data Intern',
             'Description': '<p>Build data tools.</p><ul><li>Python</li></ul>',
             'jobLocation': [{'@type': 'Place', 'Address': {'@type': 'PostalAddress', 'addressLocality': 'Springfield, IL', 'addressRegion': 'IL',
                                                            'addressCountry': {'@type': 'Country', 'Name': 'US'}}}],
             'HiringOrganization': {'@type': 'Organization', 'Name': 'Northwind Labs'}}
        item, p = self.read(f'<html><body><script type="application/ld+json">{json.dumps(j)}</script></body></html>')
        self.assertEqual((p['company'], p['role'], p['location'], p['posted']), ('Northwind Labs', 'Data Intern', 'Springfield, IL, US', '2026-11-02'))
        self.assertIn('- Python', p['description'])
        self.assertEqual(item['apply_url'], f'{CORNERSTONE_FORM}?c=northwind')

    def test_a_page_without_job_data_goes_to_the_browser(self):  # a closed posting's page looks like some open ones'
        item, _ = self.read('<html><body><div id="root"></div></body></html>')
        self.assertIs(item['ok'], False)
        self.assertNotIn('closed', item)
        self.assertIn('may have closed', item['error'])

    def test_a_postings_page_and_its_form_are_one_posting(self):
        for link in (CORNERSTONE_PAGE, CORNERSTONE_FORM, f'{CORNERSTONE}/requisition/123'):
            self.assertEqual(fp.parse(link)[1]['id'], '123', link)
            self.assertEqual(fp.url_key(link), fp.url_key(CORNERSTONE_FORM), link)
            self.assertTrue(fi.posting_keys(link) & fi.posting_keys(CORNERSTONE_FORM), link)
        for other in (f'{CORNERSTONE}/requisition/124/application', CORNERSTONE_FORM.replace('northwind', 'contoso')):
            self.assertNotEqual(fp.url_key(other), fp.url_key(CORNERSTONE_FORM), other)
        self.assertEqual(fp.parse(f'{CORNERSTONE}/home?c=northwind'), ('cornerstone', None))


class FindsWhereTheFormIs(FakesSites):
    def test_reads_the_id_from_eightfold_links(self):
        for url in (EIGHTFOLD_JOB, f'{EIGHTFOLD}/careers?pid=1234567&domain=northwind.example.com',
                    f'{EIGHTFOLD}/careers/apply?pid=1234567'):
            site, ids = fp.parse(url)
            self.assertEqual(site, 'eightfold', url)
            self.assertEqual(ids['id'], '1234567', url)
        self.assertEqual(fp.parse(f'{EIGHTFOLD}/careers?query=intern'), ('eightfold', None))

    def test_microsofts_careers_site_is_read_as_an_eightfold_one(self):
        self.assertEqual(fp.parse('https://apply.careers.microsoft.com/careers/job/1234567')[0], 'eightfold')

    def test_a_closed_eightfold_posting_is_closed(self):
        self.sites((DETAILS, 404, NOT_FOUND, None))
        with self.assertRaises(fp.Closed):
            fp.eightfold(fp.parse(EIGHTFOLD_JOB)[1])

    def test_an_eightfold_lookup_that_fails_some_other_way_falls_back_to_the_page(self):
        # A bad lookup answers an HTML 404 page, not Eightfold's JSON answer: that says nothing about the posting.
        self.sites((DETAILS, 404, '<html><h1>Position not found</h1></html>', None), (EIGHTFOLD_JOB, 200, job_page(), None),
                   (JOB_DATA, 200, {'id': 1234567, 'apply_redirect_url': None}, None))
        p = fp.eightfold(fp.parse(EIGHTFOLD_JOB)[1])
        self.assertEqual(p['company'], 'Northwind Labs')
        self.assertNotIn('apply_url', p)

    def test_an_eightfold_posting_that_takes_applications_elsewhere_gets_that_address(self):
        # The redirect's query starts with "&"; with "?" in its place the site sends it on to the posting's page.
        fixed = INVITE.replace('&', '?', 1)
        self.sites((DETAILS, 200, OPEN, None), (EIGHTFOLD_JOB, 200, job_page(), None),
                   (JOB_DATA, 200, {'id': 1234567, 'apply_redirect_url': INVITE}, None), (fixed, 200, SF_OPEN, SF_JOB))
        p = fp.eightfold(fp.parse(EIGHTFOLD_JOB)[1])
        self.assertEqual(p['role'], 'Software Engineering Intern - Summer 2027')
        self.assertEqual(p['apply_url'], SF_JOB)

    def test_an_eightfold_posting_whose_other_site_says_it_closed_is_closed(self):
        self.sites((DETAILS, 200, OPEN, None), (EIGHTFOLD_JOB, 200, job_page(), None),
                   (JOB_DATA, 200, {'id': 1234567, 'apply_redirect_url': INVITE}, None),
                   (INVITE.replace('&', '?', 1), 200, SF_GONE, SF_JOB))
        with self.assertRaises(fp.Closed):
            fp.eightfold(fp.parse(EIGHTFOLD_JOB)[1])

    def test_a_company_page_that_sends_applicants_to_oracle_gets_its_oracle_address(self):
        self.sites((COMPANY_JOB, 200, job_page(APPLY_AT_ORACLE), None), ORACLE_SITE,
                   (ORACLE_DATA, 200, {'items': [{'Title': 'Software Engineering Intern'}]}, None))
        p = fp.other({'url': COMPANY_JOB})
        self.assertEqual(p['apply_url'], ORACLE_JOB)

    def test_a_company_page_whose_oracle_posting_is_gone_goes_to_the_browser_at_oracle(self):
        self.sites((COMPANY_JOB, 200, job_page(APPLY_AT_ORACLE), None), ORACLE_SITE, (ORACLE_DATA, 200, {'items': []}, None))
        with tempfile.TemporaryDirectory() as out:
            item, p = fp.fetch_item(1, COMPANY_JOB, out, None, None, set())
        self.assertIs(item['ok'], False)
        self.assertNotIn('closed', item)
        self.assertEqual(item['apply_url'], ORACLE_JOB)

    def test_an_oracle_link_for_another_job_is_not_this_postings_form(self):
        other_job = APPLY_AT_ORACLE.replace('4321', '9876')
        self.sites((COMPANY_JOB, 200, job_page(other_job), None))
        self.assertNotIn('apply_url', fp.other({'url': COMPANY_JOB}))


SF_FORM = 'https://career9.successfactors.com/career?career_ns=job_listing&company=northwind&career_job_req_id=5550001'
SF_SIGN_IN = ('https://career9.successfactors.com/career?company=northwind'
              '&login_ns=login&career_ns=job_application&lang=en_US')
SF_SERVER = '''<script>var site = {"ssoCompanyId"   : 'northwind', "ssoUrl"  : 'https://career9.successfactors.com'};</script>'''


class FindsTheSuccessFactorsSignInPage(FakesSites):
    def fetch(self, body, url=SF_JOB):
        self.sites((url, 200, body, None))
        with tempfile.TemporaryDirectory() as out:
            item, _ = fp.fetch_item(1, url, out, None, None, set())
            return item, Path(item['file']).read_text(encoding='utf-8') if item.get('file') else ''

    def test_a_job_page_that_names_its_server_gives_the_sign_in_page(self):
        item, text = self.fetch(SF_OPEN.replace('</body>', SF_SERVER + '</body>'))
        self.assertEqual(item['sign_in_url'], SF_SIGN_IN)
        self.assertNotIn('apply_url', item)  # the form is still opened from the job's page
        self.assertIn(f'- Sign in at: {SF_SIGN_IN}\n', text)

    def test_a_job_page_with_json_ld_gives_it_too(self):
        item, _ = self.fetch(job_page(SF_SERVER, description='<p>Build data tools.</p>'))
        self.assertTrue(item['ok'])
        self.assertEqual(item['sign_in_url'], SF_SIGN_IN)

    def test_a_posting_it_cannot_read_still_gives_it(self):
        no_description = job_page(SF_SERVER, description='')
        for url, body in ((SF_JOB, f'<html><body>{SF_SERVER}</body></html>'), (SF_JOB, no_description), (SF_FORM, '<html><body></body></html>')):
            with self.subTest(url=url, body=body):
                item, _ = self.fetch(body, url)
                self.assertFalse(item['ok'])
                self.assertEqual(item['sign_in_url'], SF_SIGN_IN)

    def test_other_sites_and_servers_get_none(self):
        for extra in ('', SF_SERVER.replace('career9.successfactors.com', 'login.example.com'), SF_SERVER.replace("'northwind'", "''")):
            with self.subTest(extra=extra):
                item, text = self.fetch(SF_OPEN.replace('</body>', extra + '</body>'))
                self.assertTrue(item['ok'])
                self.assertNotIn('sign_in_url', item)
                self.assertNotIn('Sign in at', text)


class ScreensPostings(unittest.TestCase):
    """screen() says skip only for clear cases; check means the main session judges it; ok goes ahead."""

    @classmethod
    def setUpClass(cls):
        cls.st = fp.user_status(PROFILE)

    def verdict(self, description, title='Software Engineering Intern - Summer 2027'):
        return fp.screen(posting(description, title), self.st)[0]

    def test_reads_the_profile(self):
        self.assertIs(self.st['citizen'], False)  # a visa in workAuthDetails
        self.assertEqual(self.st['visa'], 'F-1')
        self.assertEqual(self.st['degree'], "Bachelor's")
        self.assertTrue(self.st['below_senior'])
        self.assertEqual(str(self.st['available_from']), '2027-06-10')
        self.assertEqual(str(self.st['available_until']), '2027-09-20')

    def test_a_plain_summer_internship_is_ok(self):
        self.assertEqual(self.verdict(SUMMER), 'ok')

    def test_a_sponsorship_line_alone_never_stops_a_student_below_senior(self):
        self.assertEqual(self.verdict(SUMMER + ' We are unable to sponsor visas for this position.'), 'ok')

    def test_work_that_may_involve_export_control_rules_no_one_out(self):
        self.assertEqual(self.verdict(SUMMER + ' This work may involve export-controlled information.'), 'ok')

    def test_required_citizenship_is_a_skip(self):
        self.assertEqual(self.verdict(SUMMER + ' Applicants must be U.S. citizens.'), 'skip')

    def test_a_required_clearance_is_a_skip(self):
        self.assertEqual(self.verdict(SUMMER + ' An active Secret security clearance is required.'), 'skip')

    def test_no_cpt_is_a_skip(self):
        self.assertEqual(self.verdict(SUMMER + ' We cannot sign CPT or OPT paperwork.'), 'skip')

    def test_a_start_before_the_student_is_free_is_a_skip(self):
        self.assertEqual(self.verdict('The internship runs from June 1 to August 14, 2027. Python and SQL.'), 'skip')

    def test_a_graduate_only_role_is_a_skip_for_an_undergraduate(self):
        self.assertEqual(self.verdict(SUMMER, title='PhD Machine Learning Research Intern'), 'skip')

    def test_a_posting_that_plainly_wants_graduate_students_is_a_skip(self):
        for line in ("Currently pursuing a Master's or PhD in Computer Science.", 'Must be pursuing a Ph.D. (enrolled student).',
                     'Currently enrolled in a Doctorate Degree program in Statistics.', "We're looking for Master's or PhD students who like data."):
            v, why = fp.screen(posting(f'<p>{SUMMER}</p><h3>Requirements</h3><ul><li>{line}</li></ul>'), self.st)
            self.assertEqual((v, why[0].split(':')[0]), ('skip', 'graduate students only'), line)

    def test_a_posting_that_also_takes_undergraduates_is_not_skipped_for_its_graduate_line(self):
        for line in ('Graduate students are encouraged to apply.', "Currently pursuing a Bachelor's or Master's degree.",
                     'Enrolled in an accredited college or university, or enrolled to continue in a graduate program.'):
            self.assertNotEqual(self.verdict(f'<p>{SUMMER}</p><h3>Requirements</h3><ul><li>{line}</li></ul>'), 'skip', line)
        two = "<ul><li>Undergraduate track: rising juniors</li><li>Research track: currently pursuing a PhD in Statistics.</li></ul>"
        self.assertNotEqual(self.verdict(f'<p>{SUMMER}</p><h3>Requirements</h3>{two}'), 'skip')

    def test_part_time_work_during_the_school_year_is_flagged(self):
        self.assertNotEqual(self.verdict('This is a part-time role, 15 hours per week during the academic year. Python.',
                                         title='Software Engineering Intern - Part-Time'), 'ok')

    def test_an_unclear_title_on_a_hardware_posting_is_flagged(self):
        # A clear hardware title never gets here: the queue drops it (ReadsRolesAndDegrees below).
        self.assertEqual(self.verdict('Summer 2027, June 15 to August 21. Draw PCB schematics, debug circuits with oscilloscopes '
                                      'and multimeters, and write Verilog for our FPGA boards.', title='Engineering Intern'), 'check')


class AppliesDespiteDates(unittest.TestCase):
    """The profile setting "Apply even when the dates don't match": dates are noted, everything else still counts."""

    EARLY = 'The internship runs from June 1 to August 14, 2027. Python and SQL.'

    def setUp(self):
        self.off, self.on = fp.user_status(PROFILE), fp.user_status(dict(PROFILE, applyDespiteDates='yes'))

    def test_a_start_before_the_student_is_free_is_only_noted(self):
        p = posting(self.EARLY)
        self.assertEqual((fp.screen(p, self.off)[0], fp.date_note(p, self.off)), ('skip', []))
        self.assertEqual(fp.screen(p, self.on)[0], 'ok')
        self.assertIn('June 1 to August 14', fp.date_note(p, self.on)[0])

    def test_a_length_past_the_students_last_day_is_only_noted(self):
        p = posting('Summer 2027 internship. You must be available for a 6 month co-op. Python and SQL.')
        self.assertEqual(fp.screen(p, self.off)[0], 'check')
        self.assertEqual(fp.screen(p, self.on)[0], 'ok')
        self.assertIn('lasts 6 months', fp.date_note(p, self.on)[0])

    def test_a_posting_whose_dates_fit_has_no_note(self):
        self.assertEqual((fp.screen(posting(SUMMER), self.on)[0], fp.date_note(posting(SUMMER), self.on)), ('ok', []))

    def test_work_in_the_school_year_still_counts(self):
        self.assertEqual(fp.screen(posting('The internship runs from January 11 to June 25, 2027. Python and SQL.'), self.on)[0], 'skip')
        self.assertNotEqual(fp.screen(posting('This is a part-time role, 15 hours per week during the academic year. Python.'), self.on)[0], 'ok')

    def test_citizenship_and_degree_still_count(self):
        for line in (' Applicants must be U.S. citizens.', ' Currently pursuing a PhD in Statistics.'):
            self.assertEqual(fp.screen(posting(self.EARLY + line), self.on)[0], 'skip', line)

    def test_a_title_or_link_with_early_months_goes_the_same_way(self):
        url = 'https://northwind.wd5.myworkdayjobs.com/External/job/Springfield/Data-Science-Intern--May-to-August-_R1'
        self.assertEqual(fp.link_screen(url, self.off, 'Summer 2027', 'Data Science Intern')[0], 'skip')
        self.assertIsNone(fp.link_screen(url, self.on, 'Summer 2027', 'Data Science Intern'))


class ReadsRolesAndDegrees(unittest.TestCase):
    def test_degree_levels(self):
        self.assertEqual(fi.degree_level('Bachelor of Science'), "Bachelor's")
        self.assertEqual(fi.degree_level('Master of Science'), "Master's")

    def test_wanted_roles_from_the_profile(self):
        wanted = fi.wanted_roles(PROFILE)
        self.assertIn('software', wanted)
        self.assertIn('data', wanted)

    def test_role_fits(self):
        wanted = fi.wanted_roles(PROFILE)
        self.assertTrue(fi.role_fits('Data Science Intern', wanted))
        self.assertTrue(fi.role_fits('Software Engineering Intern', wanted))
        self.assertFalse(fi.role_fits('Mechanical Engineering Intern', wanted))

    def test_the_queue_drops_other_kinds_of_role(self):
        wanted = fi.wanted_roles(PROFILE)
        self.assertIs(fi.listing_fits('Hardware Engineering Intern', '', wanted), False)
        self.assertIsNot(fi.listing_fits('Data Analyst Intern', '', wanted), False)

    def test_new_grad_jobs_are_not_internships(self):
        self.assertTrue(fi.not_internship('Software Engineer, New Grad 2027', 'Summer 2027'))
        self.assertTrue(fi.not_internship('Intern Conversion - Software Engineer', 'Summer 2027'))  # for the company's own interns
        self.assertFalse(fi.not_internship('Software Engineering Intern', 'Summer 2027'))


class KnowsTerms(unittest.TestCase):
    def test_a_term_is_over_once_its_season_ends(self):
        day = mock.Mock(wraps=dt.date, today=lambda: dt.date(2027, 1, 1))
        with mock.patch.object(fi.dt, 'date', day):
            for term, over in (('Summer 2026', True), ('Fall 2026', True), ('Winter 2026', True), ('Winter 2027', False), ('Summer 2027', False), ('N/A', False)):
                self.assertEqual(fi.term_over(term), over, term)
            self.assertTrue(fi.term_unknown({'terms': ['Summer 2026', 'Fall 2026']}, 'Summer 2027'))
            for terms in (['Summer 2026', 'Summer 2027'], ['Fall 2026', 'Winter 2027'], None):
                self.assertFalse(fi.term_unknown({'terms': terms}, 'Summer 2027'), terms)

    def test_the_terms_a_posting_names(self):
        for text, other in (('Our Summer 2027 internship.', False), ('Spring/Summer 2027 internship.', False), ('2027 Summer Intern', False), ('Join us for Fall 2026.', True),
                            ('This is a Spring 2027 co-op.', True), ('You will graduate in Spring 2028.', False), ('Enrolled for the Fall 2027 semester.', False),
                            ('Build data tools.', False)):
            self.assertEqual(fi.posting_other_term({'role': 'Data Intern', 'description': text}, 'Summer 2027'), other, text)
        self.assertTrue(fi.posting_other_term({'role': 'Data Intern, Fall 2026', 'description': 'Also in Summer 2027.'}, 'Summer 2027'))


class TellsPostingsApart(unittest.TestCase):
    """Is this posting the one in a tracker row? By the job's ID, wherever the link holds it."""

    def test_two_jobs_of_one_company_are_two_postings(self):
        for a, b in ((UKG_JOB, UKG_JOB[:-1] + '1'), (ADP_JOB, ADP_JOB.replace('1_2', '3_2')), (PAYCOR_JOB, PAYCOR_JOB.replace('b2', 'c3')),
                     ('https://myjobs.adp.com/northwind/cx/job-details?reqId=5001', 'https://myjobs.adp.com/northwind/cx/job-details?reqId=5002'),
                     ('https://northwind.tbe.taleo.net/ats/careers/v2/viewRequisition?org=NW&cws=41&rid=934',
                      'https://northwind.tbe.taleo.net/ats/careers/v2/viewRequisition?org=NW&cws=41&rid=935')):
            self.assertNotEqual(fp.url_key(a), fp.url_key(b), a)

    def test_one_job_copied_two_ways_is_one_posting(self):
        for a, b in ((UKG_JOB, UKG_JOB + '&utm_source=list&sourceId'), ('https://jobs.jobvite.com/northwind/job/oAbc', 'https://jobs.jobvite.com/northwind/job/oAbc?nl=1&fr=false'),
                     ('https://jobs.lever.co/northwind/1234/apply', 'https://www.jobs.lever.co/northwind/1234?fbclid=x&utm_id=7')):
            self.assertEqual(fp.url_key(a), fp.url_key(b), a)
        self.assertTrue(fi.posting_keys(PAYCOR_JOB) & fi.posting_keys(PAYCOR_FORM))

    def test_a_link_with_or_without_the_company_or_title_is_one_posting(self):
        workable, phenom = 'https://apply.workable.com', 'https://careers.example.com/us/en/job'
        for a, b, other in ((f'{workable}/j/A1B2C3D4E5', f'{workable}/northwind/j/A1B2C3D4E5/apply', f'{workable}/j/A1B2C3D4E6'),
                            (f'{phenom}/R1234', f'{phenom}/R1234/Data-Intern', f'{phenom}/R1235/Data-Intern')):
            self.assertEqual(fp.url_key(a), fp.url_key(b), a)
            self.assertTrue(fi.posting_keys(a) & fi.posting_keys(b), a)
            self.assertNotEqual(fp.url_key(a), fp.url_key(other), other)
            self.assertFalse(fi.posting_keys(a) & fi.posting_keys(other), other)


class KnowsWhatWasDone(unittest.TestCase):
    """What a line below '# done' and a tracker row say: a posting that had only closed can open again."""

    def test_a_done_lines_reason(self):
        start = 'https://careers.example.com/jobs/1  # Contoso | Data Intern | Springfield, IL | posted 2026-12-01 | fame 4'
        for said, kind in ((' | skipped: posting closed', 'closed'), (' | picked 2026-12-02 | skipped: closed', 'closed'), (' # skipped: posting closed', 'closed'),
                           ('', 'see tracker'), (' | picked 2026-12-02', 'see tracker'), (' | skipped: already in the tracker', 'see tracker'),
                           (' | skipped: U.S. citizenship required', 'stands'), (' | picked 2026-12-02 | submitted 2026-12-02', 'stands'),
                           (' | skipped: posting closed; also no F-1', 'stands')):
            self.assertEqual(fi.done_kind(start + said), kind, said)
        self.assertEqual(fi.done_kind('https://careers.example.com/jobs/1  # submitted'), 'stands')

    def test_places(self):
        for a, b, same in (('Springfield, IL', 'Portland, OR', False), ('Springfield, IL', 'HQ Springfield IL', True), ('Springfield, IL', '', True),
                           ('Remote in USA', 'Remote (US)', True), ('NYC', 'New York, NY', True)):
            self.assertEqual(fi.same_place(fi.place_set(a), fi.place_set(b)), same, (a, b))


def listing(n, title='Software Engineering Intern', company='Northwind Labs', **extra):
    """A made-up SimplifyJobs listing."""
    return {'company_name': company, 'title': title, 'url': f'https://careers.example.com/jobs/{n}', 'locations': ['Springfield, IL'],
            'date_posted': time.time() - n * 86400, 'terms': ['Summer 2027'], 'active': True, 'is_visible': True,
            'degrees': ["Bachelor's"], 'sponsorship': 'Other', 'category': 'Software', **extra}


class AddsNewPostings(FakesSites):
    """find_internships.py --append on a made-up folder, with the job lists and postings answered from tables."""

    def setUp(self):
        super().setUp()
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.folder, self.temp = Path(self.dir.name, 'jobs'), Path(self.dir.name, 'temp')
        for d in (self.folder, self.temp):
            d.mkdir()
        (self.folder / 'profile.json').write_text(json.dumps(PROFILE), encoding='utf-8')
        self.jobs = self.folder / 'jobs.txt'
        self.addCleanup(fi.unlock_queue)  # before the folder goes: Windows won't delete an open file
        for p in (mock.patch.object(tempfile, 'gettempdir', lambda: str(self.temp)), mock.patch.object(fi, 'RETRY_AFTER', (0, 0))):
            p.start()
            self.addCleanup(p.stop)

    def run_append(self, *answers, args=('--append',)):
        """What the script prints, with SimplifyJobs answered as given and the other lists empty."""
        self.sites(*answers)
        said = io.StringIO()
        with mock.patch.object(sys, 'argv', ['find_internships.py', '--folder', str(self.folder), *args]), mock.patch('sys.stdout', said):
            with self.assertRaises(SystemExit) as stop:
                fi.main()
        return json.loads(said.getvalue()), stop.exception.code

    def queue(self):
        above, _, below = self.jobs.read_text(encoding='utf-8').partition('# done')
        return above, below

    def page(self, n, description, title='Software Engineering Intern'):
        return f'https://careers.example.com/jobs/{n}', 200, job_page(title=title, description=description), None

    def test_a_new_posting_that_rules_the_user_out_goes_below_done(self):
        self.jobs.write_text('# done\n', encoding='utf-8')
        out, code = self.run_append(
            (fi.SOURCE, 200, [listing(1), listing(2, 'Data Science Intern'), listing(3, 'Data Analyst Intern'), listing(4, 'Backend Engineer Intern')], None),
            self.page(1, SUMMER), self.page(2, SUMMER + ' Applicants must be U.S. citizens.', 'Data Science Intern'),
            ('https://careers.example.com/jobs/3', 200, '<p>This position has been filled.</p>', None), ('https://careers.example.com/jobs/4', 403, '', None))
        above, below = self.queue()
        self.assertEqual((code, out['added_to_jobs_txt'], out['read'], out['not_read']), (0, 2, 3, 1))
        self.assertEqual(out['ruled_out'], {'U.S. citizenship required': 1, 'posting closed': 1})
        for n in (1, 4):  # fits; couldn't be read, so the pick decides
            self.assertIn(f'jobs/{n} ', above)
        self.assertRegex(below, r'jobs/2 .*\| skipped: U\.S\. citizenship required')
        self.assertRegex(below, r'jobs/3 .*\| skipped: posting closed')

    def test_a_job_with_other_dates_is_added_when_the_user_applies_despite_them(self):
        early = self.page(1, AppliesDespiteDates.EARLY)
        for setting, added in (('', 0), ('yes', 1)):
            (self.folder / 'profile.json').write_text(json.dumps(dict(PROFILE, applyDespiteDates=setting)), encoding='utf-8')
            self.jobs.write_text('', encoding='utf-8')
            out, _ = self.run_append((fi.SOURCE, 200, [listing(1)], None), early)
            self.assertEqual(out['added_to_jobs_txt'], added, setting)
            self.assertEqual(self.queue()[0].count("| dates don't match"), added)
            fi.unlock_queue()
            for f in self.temp.glob('*.json'):  # the next run downloads the list again
                f.unlink()

    def tracker(self, *rows):
        """Made-up tracker rows: (job number, status, next_step, place)."""
        rows = [{'id': f'A{n}', 'company': 'Northwind Labs', 'role': 'Software Engineering Intern', 'status': status, 'next_step': why, 'location': place,
                 'date_added': '2026-11-01', 'posting_url': f'https://careers.example.com/jobs/{n}'} for n, status, why, place in rows]
        index = {}
        for row in rows:
            for k in fi.posting_keys(row['posting_url']) | {fi.name_key(row['company'], row['role'])}:
                if k not in index or fi.standing(row) < fi.standing(index[k]):
                    index[k] = row
        p = mock.patch.object(fi, 'tracker_index', lambda folder: index)
        p.start()
        self.addCleanup(p.stop)

    def tidied(self):
        """The job numbers still above '# done' after --tidy."""
        fi.unlock_queue()
        with mock.patch.object(fi, 'cached_categories', dict):
            fi.tidy(str(self.folder))
        fi.unlock_queue()
        return sorted(l.split()[0].rsplit('/', 1)[1] for l in self.queue()[0].splitlines() if l.strip())

    def test_one_title_in_two_cities_is_two_jobs(self):
        for status, why in (('Submitted', ''), ('Skipped', 'U.S. citizenship required')):
            with self.subTest(status=status):
                self.tracker((90, status, why, 'Springfield, IL'))
                self.jobs.write_text('', encoding='utf-8')
                portland = {'@type': 'Place', 'address': {'@type': 'PostalAddress', 'addressLocality': 'Portland', 'addressRegion': 'OR', 'addressCountry': 'US'}}
                page = 'https://careers.example.com/jobs/1', 200, job_page(title='Software Engineering Intern', description=SUMMER, jobLocation=portland), None
                out, _ = self.run_append((fi.SOURCE, 200, [listing(1, locations=['Portland, OR']), listing(2)], None), page, self.page(2, SUMMER))
                self.assertEqual(out['added_to_jobs_txt'], 1)
                self.assertNotIn('jobs/2 ', self.jobs.read_text(encoding='utf-8'))
                self.assertEqual(self.tidied(), ['1'])
                fi.unlock_queue()
                for f in self.temp.glob('*.json'):
                    f.unlink()

    def test_a_term_that_is_over_is_read_first(self):
        over = {'terms': ['Summer 2020']}
        lists = (fi.SOURCE, 200, [listing(1, **over), listing(2, 'Data Science Intern', **over), listing(3, 'Data Analyst Intern', **over),
                                  listing(4, 'Backend Engineer Intern', **over), listing(5, 'Quality Intern', **over)], None)
        pages = (self.page(1, SUMMER), self.page(2, 'This is a Fall 2026 internship.', 'Data Science Intern'), ('https://careers.example.com/jobs/3', 403, '', None),
                 self.page(4, 'You will write Python. This is a part-time internship during the school year.', 'Backend Engineer Intern'))
        self.jobs.write_text('# done\n', encoding='utf-8')
        out, _ = self.run_append(lists, *pages)
        above, below = self.queue()
        self.assertEqual((out['matches'], out['added_to_jobs_txt'], out['read_first']['to_read'], out['read_first']['could_not_read']), (0, 1, 4, 1))
        self.assertIn('jobs/1 ', above)
        self.assertRegex(below, r'jobs/2 .*\| skipped: the posting names another term')
        self.assertRegex(below, r'jobs/4 .*\| skipped: ')
        for n in (3, 5):  # not readable, and a title that names no kind of role
            self.assertNotIn(f'jobs/{n} ', above + below)
        fi.unlock_queue()
        out, _ = self.run_append(lists, *pages)
        self.assertEqual((out['added_to_jobs_txt'], out['read_first']['to_read'], out['read_first']['tried_in_the_last_week']), (0, 0, 1))

    def test_a_job_that_had_closed_comes_back_when_it_is_open(self):
        gone = ('https://careers.example.com/jobs/2', 200, '<p>This position has been filled.</p>', None)
        self.tracker((1, 'Skipped', 'Posting closed', 'Springfield, IL'), (3, 'Skipped', 'Posting closed; U.S. citizenship required', 'Portland, OR'))
        before = ['# done', 'https://careers.example.com/jobs/1  # Northwind Labs | Software Engineering Intern | Springfield, IL | posted 2026-11-01',
                  'https://careers.example.com/jobs/2  # Northwind Labs | Data Intern | Springfield, IL | posted 2026-11-01 | skipped: posting closed']
        self.jobs.write_text('\n'.join(before) + '\n', encoding='utf-8')
        out, _ = self.run_append((fi.SOURCE, 200, [listing(1), listing(2, 'Data Intern'), listing(3, locations=['Portland, OR'])], None),
                                 self.page(1, SUMMER), gone, self.page(3, SUMMER))
        above, below = self.queue()
        self.assertEqual(out['added_to_jobs_txt'], 1)
        self.assertRegex(above, r'jobs/1 .*\| open again')
        self.assertNotIn('jobs/3 ', above + below)
        self.assertEqual(below.count('jobs/2 '), 1)  # still closed: no second line
        self.assertEqual(self.tidied(), ['1'])

    def test_adds_from_the_two_automatic_lists(self):
        job_of = lambda n, title, **extra: {'company': 'Contoso', 'title': title, 'location': 'Springfield, IL', 'url': f'https://careers.example.com/jobs/{n}', 'is_open': True,
                                            'season': 'Summer 2027', 'season_inferred': False, 'sponsorship': 'unknown', 'category': 'Software', 'posted_at': '2026-12-01T00:00:00Z', **extra}
        zshah = {str(n): x for n, x in enumerate([job_of(1, 'Software Engineer Intern'), job_of(2, 'Data Engineer Intern', is_open=False), job_of(3, 'Backend Engineer Intern', season='Fall 2026')])}
        row = '| **[{0}](https://lists.example.com/{0})** \U0001f195 | {1} | {2} | [Apply](https://careers.example.com/jobs/{3}) | <a href="https://lists.example.com/t">Tailor</a> | 3d |'
        resumax = '\n'.join(['| Company | Role | Location | Apply | Tailor | Age |', '|---|---|---|:--:|:--:|--:|', row.format('northwind-jobs', 'Software Engineering\u2026', 'Springfield, us', 5),
                             row.format('northwind-jobs', 'Data Engineering Intern', 'Porto, pt', 6), row.format('northwind-jobs', 'Data Science Intern', 'Springfield, us', 7),
                             row.format('fabrikam-jobs', 'Backend Engineer Intern', 'Reykjavik', 8), row.format('fabrikam-jobs', 'Web Developer Intern', 'Springfield', 9)])
        self.jobs.write_text('', encoding='utf-8')
        pages = [self.page(n, SUMMER, t) for n, t in ((1, 'Software Engineer Intern'), (5, 'Software Engineering Intern'), (6, 'Data Engineering Intern'))]
        for n, t, city in ((8, 'Backend Engineer Intern', 'Reykjavik'), (9, 'Web Developer Intern', 'Springfield')):  # a city named alone
            place = {'@type': 'Place', 'address': {'@type': 'PostalAddress', 'addressLocality': city}}
            pages.append((f'https://careers.example.com/jobs/{n}', 200, job_page(title=t, description=SUMMER, jobLocation=place), None))
        out, _ = self.run_append((fi.SOURCE, 200, [listing(40, 'Data Analyst Intern', active=False)], None), (fi.ZSHAH['url'], 200, zshah, None), (fi.RESUMAX['url'], 200, resumax, None),
                                 *pages, ('https://careers.example.com/jobs/7', 403, '', None))
        text = self.jobs.read_text(encoding='utf-8')
        self.assertEqual(out['added_to_jobs_txt'], 3, out)
        above, below = text.split('# done')
        self.assertIn('jobs/9 ', above)
        self.assertRegex(below, r'jobs/8 .*\| skipped: not in the U\.S\.')
        self.assertIn('jobs/1  # Contoso | Software Engineer Intern | Springfield, IL', text)
        self.assertRegex(text, r'jobs/5  # Northwind Labs \| Software Engineering Intern \| Springfield, IL')  # named from the posting, not the list
        for n in (2, 3, 6, 7):  # closed, another term, abroad, not readable
            self.assertNotIn(f'jobs/{n} ', text)

    def test_a_new_list_that_is_down_does_not_stop_the_search(self):
        self.jobs.write_text('', encoding='utf-8')
        out, code = self.run_append((fi.SOURCE, 200, [listing(1)], None), self.page(1, SUMMER))
        self.assertEqual((code, out['added_to_jobs_txt']), (0, 1))
        self.assertIn(fi.ZSHAH['repo'], [f['source'] for f in out['sources_failed']])

    def test_nothing_is_added_without_simplifyjobs(self):
        self.jobs.write_text('https://careers.example.com/jobs/9  # Contoso | Data Intern\n', encoding='utf-8')
        before = self.jobs.read_bytes()
        row = [{'company_name': 'Fabrikam', 'title': 'Data Intern', 'url': 'https://careers.example.com/jobs/5', 'locations': ['Springfield, IL'],
                'date_posted': time.time(), 'season': 'Summer', 'active': True, 'is_visible': True}]
        for args in (('--append',), ('--sort',)):
            out, code = self.run_append((fi.SOURCE, 503, '', None), (fi.VANSH['url'], 200, row, None), args=args)
            self.assertEqual((out['ok'], out['code'], code), (False, 'SIMPLIFYJOBS_DOWN', 6))
            self.assertEqual(self.jobs.read_bytes(), before)

    def test_a_copy_from_this_week_stands_in_for_a_list_that_is_down(self):
        copy = self.temp / fi.SIMPLIFY_CACHE
        copy.write_text(json.dumps([listing(1), listing(2, 'Data Science Intern', active=False)]), encoding='utf-8')
        for days, code_wanted in ((2, 0), (fi.COPY_DAYS + 1, 6)):
            self.jobs.write_text('', encoding='utf-8')
            then = time.time() - days * 86400
            os.utime(copy, (then, then))
            out, code = self.run_append((fi.SOURCE, 503, '', None), self.page(1, SUMMER))
            self.assertEqual(code, code_wanted, days)
            if not code_wanted:
                self.assertEqual(out['added_to_jobs_txt'], 1)  # the copy says the other one closed
                self.assertEqual(out['sources_from_older_copy'], [{'source': fi.REPO, 'copy_from': dt.date.fromtimestamp(then).isoformat()}])


HOLD_THE_QUEUE = """
import sys
sys.path.insert(0, sys.argv[1])
import find_internships as fi
print(fi.lock_queue(sys.argv[2]), flush=True)
sys.stdin.read()
"""


class PutsOtherDatesLast(FakesSites):
    """Jobs whose dates don't fit (applyDespiteDates) wait behind every job whose dates do."""

    def setUp(self):
        super().setUp()
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.addCleanup(fi.unlock_queue)
        self.jobs = Path(self.dir.name, 'jobs.txt')
        self.profile = dict(PROFILE, applyDespiteDates='yes')
        Path(self.dir.name, 'profile.json').write_text(json.dumps(self.profile), encoding='utf-8')

    def line(self, n, company, role='Software Engineer Intern', tags='| fame 4'):
        return f'https://careers.example.com/jobs/{n}  # {company} | {role} | Springfield, IL | posted 2026-12-0{n} {tags}'

    def links(self):
        return [l.split()[0][-1] for l in self.jobs.read_text(encoding='utf-8').split('# done')[0].splitlines() if l.strip()]

    def test_the_queue_sorts_them_last_and_by_fame(self):
        off = "| fame {} | dates don't match"
        lines = [self.line(1, 'Contoso', tags=off.format(4)), self.line(2, 'Fabrikam', tags=off.format(1)), self.line(3, 'Northwind', tags='| fame 4'),
                 self.line(4, 'Adatum', tags='| fame 2')]
        self.assertEqual([l.split()[0][-1] for l in fi.sort_queue(lines, {})], ['4', '3', '2', '1'])

    def test_a_job_skipped_for_its_dates_once_stays_in_the_queue(self):
        rows = [{'id': f'A{n}', 'company': c, 'role': 'Software Engineer Intern', 'status': status, 'location': '', 'date_added': '2026-11-01',
                 'posting_url': f'https://careers.example.com/jobs/{n}'} for n, c, status in ((1, 'Contoso', 'Skipped'), (2, 'Fabrikam', 'Skipped'), (3, 'Adatum', 'Submitted'))]
        tag = "| fame 4 | dates don't match"
        self.jobs.write_text('\n'.join([self.line(1, 'Contoso'), self.line(2, 'Fabrikam', tags=tag), self.line(3, 'Adatum', tags=tag)]) + '\n', encoding='utf-8')
        with mock.patch.object(fi, 'cached_categories', dict), \
                mock.patch.object(fi, 'tracker_index', lambda folder: {k: r for r in rows for k in fi.posting_keys(r['posting_url'])}):
            fi.tidy(self.dir.name)
        self.assertEqual(self.links(), ['2'])

    def test_a_batch_takes_them_only_when_the_others_run_out(self):
        pages = {1: AppliesDespiteDates.EARLY, 2: SUMMER, 3: SUMMER, 4: AppliesDespiteDates.EARLY}
        for asked, taken in ((2, ['2', '3']), (4, ['2', '3', '1', '4'])):
            with self.subTest(asked=asked):
                names = {1: 'Contoso', 2: 'Fabrikam', 3: 'Adatum', 4: 'Tailspin'}
                self.jobs.write_text('\n'.join(self.line(n, c) for n, c in names.items()) + '\n', encoding='utf-8')
                self.sites(*((f'https://careers.example.com/jobs/{n}', 200,
                              job_page(description=d, hiringOrganization={'@type': 'Organization', 'name': names[n]}), None) for n, d in pages.items()))
                args = mock.Mock(jobs=str(self.jobs), pick=asked, out_dir=str(Path(self.dir.name, f'out{asked}')), refill=False,
                                 profile=str(Path(self.dir.name, 'profile.json')))
                said = io.StringIO()
                with mock.patch('sys.stdout', said):
                    fp.pick_batch(args, fp.user_status(self.profile), [], None)
                out = json.loads(said.getvalue())
                self.assertEqual([p['url'][-1] for p in out['picks']], taken)
                self.assertEqual(sum("dates don't match" in s for s in out['summary']), len(taken) - 2)
                marked = [l.split()[0][-1] for l in self.jobs.read_text(encoding='utf-8').splitlines() if fi.dates_off(l)]
                self.assertEqual(marked, ['1'] if asked == 2 else ['1', '4'])
                self.assertEqual(out['fetched'], 3 if asked == 2 else 4)  # each read once


class LimitsNewSignIns(unittest.TestCase):
    """UKG, Paycom and ClearCompany ask for a new sign-in for each company, so a batch takes two such jobs in all."""
    UKG = 'https://recruiting2.ultipro.com/{}/JobBoard/1/OpportunityDetail?opportunityId=1'
    LINKS = {'Contoso': UKG.format('CON1'), 'Fabrikam': 'https://www.paycomonline.net/v4/ats/web.php/portal/F/jobs/2',
             'Adatum': 'https://adatum.rec.pro.ukg.net/ADA/JobBoard/3/OpportunityDetail?opportunityId=3',
             'Tailspin': 'https://apply.clearcompany.com/tailspin?jobId=4', 'Litware': 'https://myjobs.adp.com/litware/cx/job-details?reqId=5',
             'Wingtip': 'https://myjobs.adp.com/wingtip/cx/job-details?reqId=6', 'Proseware': 'https://careers.example.com/jobs/7',
             'Humongous': 'https://careers.example.com/jobs/8'}

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.addCleanup(fi.unlock_queue)
        self.jobs = Path(self.dir.name, 'jobs.txt')
        self.jobs.write_text('\n'.join(f'{url}  # {c} | Software Engineer Intern | Springfield, IL | posted 2026-12-01 | fame 4' for c, url in self.LINKS.items()) + '\n', encoding='utf-8')
        Path(self.dir.name, 'profile.json').write_text(json.dumps(PROFILE), encoding='utf-8')
        self.leads_to = {}  # a company's own page -> where its form is

    def pick(self, n, folder='one', refill=False):
        """The companies picked and those held for their sign-in, with every posting left for the browser to read."""
        fetched = []

        def fetch_item(number, url, *rest):
            fetched.append(url)
            return {'url': url, 'ok': False, 'error': 'not read here', 'apply_url': self.leads_to.get(url)}, None
        args = mock.Mock(jobs=str(self.jobs), pick=n, out_dir=str(Path(self.dir.name, folder)), refill=refill, profile=str(Path(self.dir.name, 'profile.json')))
        said = io.StringIO()
        with mock.patch.object(fp, 'fetch_item', fetch_item), mock.patch('sys.stdout', said):
            fp.pick_batch(args, fp.user_status(PROFILE), [], None)
        fi.unlock_queue()
        out = json.loads(said.getvalue())
        self.fetched = len(fetched)
        return [p['company'] for p in out['picks']], [h.split(':')[0] for h in out['held'] if h.endswith('(2 UKG, Paycom or ClearCompany per batch)')]

    def test_a_batch_takes_two_and_other_jobs_take_the_place_of_the_rest(self):
        self.assertEqual(self.pick(5), (['Contoso', 'Fabrikam', 'Litware', 'Wingtip', 'Proseware'], ['Adatum', 'Tailspin']))
        self.assertEqual(self.fetched, 5)  # the held ones aren't read

    def test_a_refill_counts_what_the_batch_has(self):
        self.pick(2)
        self.assertEqual(self.pick(2, refill=True), (['Litware', 'Wingtip'], ['Adatum', 'Tailspin']))

    def test_the_next_batch_that_day_takes_the_held_ones(self):
        self.pick(5)
        self.assertIn('| held: 2 UKG, Paycom or ClearCompany per batch', self.jobs.read_text(encoding='utf-8'))
        self.assertEqual(self.pick(3, folder='two'), (['Adatum', 'Tailspin', 'Humongous'], []))
        self.assertNotIn('held:', self.jobs.read_text(encoding='utf-8'))

    def test_a_companys_own_page_that_leads_there_counts(self):
        self.leads_to[self.LINKS['Proseware']] = self.UKG.format('PRO7')
        self.assertEqual(self.pick(5), (['Contoso', 'Fabrikam', 'Litware', 'Wingtip', 'Humongous'], ['Adatum', 'Tailspin', 'Proseware']))


class SharesTheQueue(unittest.TestCase):
    """Two batches at once: one picks at a time, and marks go onto jobs.txt as it is when they're written."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.jobs = Path(self.dir.name, 'jobs.txt')

    def test_a_second_batch_waits_and_then_says_the_queue_is_busy(self):
        self.jobs.write_text('', encoding='utf-8')
        other = subprocess.Popen([sys.executable, '-B', '-c', HOLD_THE_QUEUE, str(Path(fi.__file__).parent), str(self.jobs)],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.addCleanup(fi.unlock_queue)
        with other:
            self.assertEqual(other.stdout.readline().strip(), 'True')
            with mock.patch.object(fi, 'QUEUE_WAIT', 0.3):
                self.assertFalse(fi.lock_queue(str(self.jobs)))
                self.assertIsNone(fp.move_skips(str(self.jobs), {'https://careers.example.com/jobs/1': 'posting closed'}))
            other.stdin.close()  # it ends
            other.wait(20)
        self.assertTrue(fi.lock_queue(str(self.jobs)))

    def test_marks_keep_what_changed_meanwhile(self):
        a, b, c, new = (f'https://careers.example.com/jobs/{n}  # Northwind Labs | Job {n}' for n in (1, 2, 3, 4))
        self.jobs.write_text('\n'.join([new, b, '', '# done', a + ' | skipped: applied']) + '\n', encoding='utf-8')
        fp.write_marks(str(self.jobs), {0: (a, 'picked 2026-12-27', None), 1: (b, 'picked 2026-12-27', None), 2: (c, None, 'posting closed')})
        self.assertEqual(self.jobs.read_text(encoding='utf-8').splitlines(),
                         [new, b + ' | picked 2026-12-27', '', '# done', a + ' | skipped: applied'])
        fp.write_marks(str(self.jobs), {0: (b, None, 'posting closed')})
        self.assertEqual(self.jobs.read_text(encoding='utf-8').splitlines(),
                         [new, '', '# done', b + ' | skipped: posting closed', a + ' | skipped: applied'])


if __name__ == '__main__':
    unittest.main()
