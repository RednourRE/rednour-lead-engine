"""Settings for the Rednour lead engine. Secrets come from environment variables
(GitHub Actions secrets) and are never written to the repo."""
import os

SLACK_BOT_TOKEN = os.environ.get("SLACK_BOT_TOKEN", "")
CLERK_USERNAME = os.environ.get("CLERK_USERNAME", "")
CLERK_PASSWORD = os.environ.get("CLERK_PASSWORD", "")
DRY_RUN = os.environ.get("DRY_RUN", "0") == "1"
CALL_LOGGER = os.environ.get("CALL_LOGGER", "0") == "1"  # number box + outcome picker on cards

# Slack users
GARRETT = "U0CJFN636V6"
CHANDLER = "U0C3Q8G6ZB3"

# Slack channels
CH_CODE_LIENS = "C0CQMN29C30"   # #code-lien-alert
CH_LIS_PENDENS = "C0C3N7272RY"  # #lis-pendens-alert
CH_PROBATE = "C0CFMUGPWD7"      # #probate-alert
CH_MAIL = "C0CQSQQMSQH"         # #mail-nurture-list
CH_FOLLOWUPS = "C0CQQ38Q6CS"    # #lead-follow-ups (system alerts)
CH_COMMERCIAL = "C0CR26P2H6D"   # #commercial-leads (Garrett: list or buy)
CH_COUNTY = "C0CQK2S4K4M"       # #county-leads

DAILY_CALL_CAP = 25
TIMEZONE = "America/New_York"
QUIET_START_HOUR = 21  # 9 PM: no @mentions until 8 AM
QUIET_END_HOUR = 8

CLERK_BASE = "https://search.jeffersondeeds.com"
PVA_LISTING = ("https://jeffersonpva.ky.gov/property-search/property-listings/"
               "?psfldAddress={addr}&propertySearchFormButton=Search&searchType=StreetSearch")
PVA_OWNER_SEARCH = ("https://jeffersonpva.ky.gov/property-search/property-listings/"
                    "?psfldOwner={name}&propertySearchFormButton=Search&searchType=OwnerSearch")
CENSUS_GEOCODER = ("https://geocoding.geo.census.gov/geocoder/locations/onelineaddress"
                   "?address={addr}&benchmark=Public_AR_Current&format=json")

# Clerk instrument types to pull, in searches of up to three types each
SEARCHES = [
    ["BLDG & HOUSING", "CITY LIEN", "LIS PENDENS"],
    ["WILL", "WILL NEW", "AFF OF DESCENT"],
    ["LIS PENDING METRO", "BOARDING LIEN", "LIS PENDENS STATE"],
]

WEST_END_ZIPS = {"40210", "40211", "40212"}
# Subdivision / area words in lis pendens legal descriptions that are West End
WEST_END_LEGAL_WORDS = ["PARKLAND", "PARK DUVALLE", "SHAWNEE", "PORTLAND", "RUSSELL",
                        "CHICKASAW", "CALIFORNIA", "PARK HILL", "ALGONQUIN", "VIRGINIA AVE",
                        "BROADWAY", "WESTERN PKY", "NORTHWESTERN"]

INSTITUTIONAL_WORDS = ["HOUSING AUTHORITY", "CHURCH", "MINISTR", "BAPTIST", "EVANGELICAL",
                       "TEMPLE", "MISSIONARY", "DIOCESE", "ARCHDIOCESE", "VOLUNTEERS OF AMERICA",
                       "COMMUNITY DEVELOPMENT", "HABITAT FOR HUMANITY", "OPTIMIST CLUB",
                       "SFR ", "SFR WORKFORCE",
                       "ALPHA SFR", "INVITATION HOMES", "VINEBROOK", "TRICON", "PROGRESS RESIDENTIAL",
                       "METRO GOVERNMENT", "COMMONWEALTH OF KENTUCKY", "UNIVERSITY", "SCHOOL",
                       "SAFE & SECURE HOUSING", "MORTGAGE ASSISTANCE CENTER"]
COMMERCIAL_VALUE_LIMIT = 750_000  # assessed value at/above this = commercial lead for Garrett
COMMERCIAL_WORDS = ["MULTIFAMILY", "APARTMENT", "CAR WASH", "PLAZA", "CENTER", "SHOPPING", "MOTEL", "HOTEL",
                    "STORAGE", "WAREHOUSE", "INDUSTRIAL", "RESTAURANT", "AUTO", "PARTNERSHIP", "FARMS"]

ENTITY_WORDS = [" LLC", " INC", " CORP", " CO ", " TRUST", "PROPERTIES", "INVEST", "HOLDINGS",
                " LP", " LTD", "PARTNERSHIP", "REAL ESTATE", "CAPITAL", " LAND TRUST"]
