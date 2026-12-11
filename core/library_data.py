"""The starter lists a new school ticks from. Courses and providers only: no student, staff or school details.

Built from the 2027 VDSS course list. Left out on purpose until checked: CUA30915 and CUA20120 (the Dance and
Music Industry rows were inconsistent), AHC204022 (code looks mistyped) and SIS20115 (may be superseded). Change this file and run `manage.py load_library` to update the lists;
it only ever adds and updates, it never removes anything a school has already copied."""

COURSES = [
    ('11236NAT', 'Certificate III in Christian Ministry and Theology'),
    ('22569VIC', 'Certificate II in Plumbing (Pre-apprenticeship)'),
    ('22614VIC', 'Certificate II in Building and Construction (Carpentry) (Pre-apprenticeship)'),
    ('22632VIC', 'Certificate II in Engineering Studies'),
    ('22647VIC', 'Certificate III in Equine Studies'),
    ('22682VIC', 'Certificate II in Electrotechnology (Pre-vocational)'),
    ('22696VIC', 'Certificate II in Renewable Energy Technologies and Applications'),
    ('ACM20121', 'Certificate II in Animal Care'),
    ('AHC20122', 'Certificate II in Agriculture'),
    ('AUR20720', 'Certificate II in Automotive Vocational Preparation (Mechanical)'),
    ('BSB20120', 'Certificate II in Workplace Skills'),
    ('BSB30120', 'Certificate III in Business'),
    ('CHC30121', 'Certificate III in Early Childhood Education and Care'),
    ('CHC30125', 'Certificate III in Early Childhood Education and Care'),
    ('CHC32015', 'Certificate III in Community Services'),
    ('CUA30720', 'Certificate III in Design Fundamentals (Graphic Design)'),
    ('CUA30920', 'Certificate III in Music (Performance)'),
    ('CUA31020', 'Certificate III in Screen and Media'),
    ('CUA40920', 'Certificate IV Music Performance (Sweethearts)'),
    ('FBP10221', 'Certificate I in Baking'),
    ('FBP20221', 'Certificate II in Baking'),
    ('FBP30121', 'Certificate III in Food Processing'),
    ('HLT33021', 'Certificate III in Allied Health Assistance'),
    ('ICT30120', 'Certificate III in Information Technology'),
    ('MSF20522', 'Certificate II in Furniture Making Pathways'),
    ('MSL30122', 'Certificate III in Laboratory Skills'),
    ('MST20722', 'Certificate II in Apparel, Fashion and Textiles'),
    ('SHB20121', 'Certificate II in Retail Cosmetics'),
    ('SHB20216', 'Certificate II in Salon Assistant'),
    ('SHB30121', 'Certificate III in Beauty Services'),
    ('SIS30122', 'Certificate III in Sport, Aquatics and Recreation'),
    ('SIT20322', 'Certificate II in Hospitality'),
    ('SIT20421', 'Certificate II in Cookery'),
    ('TLI20421', 'Certificate II in Supply Chain'),
    ('TLI30325', 'Certificate III in Supply Chain'),
]

# Registered training organisations: (name, RTO code); the code is blank where the source list did not give one.
RTOS = [
    ('Gordon Institute of TAFE', '3044'),
    ('AIET', '121314'),
    ('National Food Institute', '3821'),
    ('Collarts (Australian College of the Arts)', '0109'),
    ('WISE Training Services', '6653'),
    ('NBC', '22518'),
    ('Dance Training Organisation (DTO)', '45789'),
    ('Centre of Excellence', '3687'),
    ('Box Hill Institute', '4687'),
    ('Quality Service Skills', '90791'),
    ('COSAMP', '41549'),
    ('Ripponlea Institute', '21230'),
    ('TLC Learning Academy', ''),
    ('SAVILE', '45452'),
    ('Evolation Learning Pty Ltd', '45219'),
    ('iVET', ''),                  # the RTO whose course St Ignatius auspices; code left for each school to enter
]

# Providers: where the class is delivered. (name, short code as used in the VDSS list). Names confirmed by the
# VET coordinator. "City" and "East Campus" (Gordon campuses) are campuses, not providers, so they are not listed.
PROVIDERS = [
    ("Bellarine Secondary College", "BSC"),
    ("Belmont High School", "BHS"),
    ("Covenant College", "COV"),
    ("Geelong High School", "GHS"),
    ("Geelong Industry Trade Training Centre", "GITTC"),
    ("Geelong Lutheran College", "GLC"),
    ("Infinite Dance Studio", "IDS"),
    ("Matthew Flinders Girls Secondary College", "MFGSC"),
    ("North Geelong High School", "NGSC"),
    ("Surf Coast Secondary College", "SCSC"),
    ("The Gordon", "Gordon"),     # also an RTO (Gordon Institute of TAFE): its campuses hang off this provider
]
