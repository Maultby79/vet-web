"""Real public course information used by the realistic demo (seed_realistic_demo). NO student information at all.

Where it comes from (checked December 2026):
* Unit codes and titles: the training.gov.au qualification documents (SIT20421, SHB30121, HLT33021, SHB20216) and the
  accredited-course documents published by the Victorian Government (22614VIC, 22682VIC).
* Nominal hours: training.gov.au does not publish hours for national training package units; Victoria sets them. These are
  the hours The Gordon (RTO 3044) lists for its VET Delivered to Secondary Students (VDSS) programs.
* "year" is the year of the two-year VDSS program the unit is normally delivered in. "Core" and "Elective" follow
  the qualification where a unit is in the packaging rules; the carpentry stream units of 22614VIC are shown as Elective
  (they are required only for the carpentry stream).

Known gaps, so nobody mistakes them for checked facts:
* SHBXCCS004 and SHBHIND002 (Salon Assistant electives) are what The Gordon lists; they could not be confirmed against the
  packaging rules independently.
* VU23735 is titled "...energy power system" in the course structure and "...energy supply system" on the unit page of the
  same document; the structure wording is used.
* Hours are The Gordon's VDSS hours. Other providers can list different hours for the same unit.
"""

PROVIDER = ("The Gordon", "Gordon")
RTO = ("Gordon Institute of TAFE", "3044")

# (provider campus names, real Gordon locations)
CAMPUSES = ["East Geelong", "Geelong City"]

# Each entry: course code (must be in core/library_data.py), campus, day, session, scored, cohort (1st year, 2nd year), units.
# unit = (code, title, hours, "Core"/"Elective", year of the program)
QUALIFICATIONS = [
    {
        "code": "22614VIC", "campus": "East Geelong", "day": "Monday", "session": "PM", "scored": None,
        "cohort": (22, 16),
        "units": [
            ("CPCWHS1001", "Prepare to work safely in the construction industry", 6, "Core", 1),
            ("CPCCWHS2001", "Apply WHS requirements, policies and procedures in the construction industry", 20, "Core", 1),
            ("CPCCOM1014", "Conduct workplace communication", 20, "Core", 1),
            ("VU23312", "Prepare for work in the building and construction industry", 18, "Core", 1),
            ("VU23313", "Interpret and apply basic plans and drawings", 25, "Core", 1),
            ("VU23320", "Identify and handle carpentry tools and equipment", 100, "Elective", 1),
            ("CPCCCM2006", "Apply basic levelling procedures", 8, "Core", 2),
            ("CPCCOM1015", "Carry out measurements and calculations", 20, "Core", 2),
            ("VU23314", "Erect and safely use working platforms", 24, "Core", 2),
            ("HLTAID010", "Provide basic emergency life support", 12, "Core", 2),
            ("VU23321", "Perform basic setting out", 24, "Elective", 2),
            ("VU23322", "Construct basic sub-floor", 48, "Elective", 2),
            ("VU23323", "Construct basic wall frames", 48, "Elective", 2),
        ],
    },
    {
        "code": "22682VIC", "campus": "East Geelong", "day": "Thursday", "session": "AM", "scored": None,
        "cohort": (9, 8),
        "units": [
            ("UEECD0007", "Apply work health and safety regulations, codes and practices in the workplace", 20, "Core", 1),
            ("UEECD0020", "Fix and secure electrotechnology equipment", 20, "Core", 1),
            ("VU23735", "Install a sustainable extra low voltage energy power system", 30, "Core", 1),
            ("VU23480", "Perform intermediate engineering computations", 40, "Core", 1),
            ("VU23736", "Prepare for work in the electrotechnology industry", 30, "Core", 1),
            ("CPCWHS1001", "Prepare to work safely in the construction industry", 6, "Core", 1),
            ("HLTAID011", "Provide First Aid", 18, "Core", 1),
            ("UEECD0042", "Solve problems in ELV single path circuits", 40, "Core", 1),
            ("VU23739", "Carry out basic network cabling for extra low voltage (ELV) equipment and devices", 30, "Core", 2),
            ("UEERA0035", "Establish the basic operating conditions of air conditioning systems", 20, "Core", 2),
            ("UEECD0019", "Fabricate, assemble and dismantle utilities industry components", 40, "Core", 2),
            ("VU23738", "Plan and complete a basic electrotechnology project", 40, "Core", 2),
            ("VU23737", "Use test instruments in the electrotechnology industry", 20, "Core", 2),
            ("UEERL0001", "Attach cords and plugs to electrical equipment for connection to a single phase 230 Volt supply",
             20, "Elective", 2),
            ("VU23740", "Perform energy sector installations of extra low voltage (ELV) single path circuits", 40,
             "Elective", 2),
        ],
    },
    {
        "code": "SIT20421", "campus": "Geelong City", "day": "Tuesday", "session": "AM", "scored": True,
        "cohort": (20, 14),
        "units": [
            ("SITHKOP009", "Clean kitchen premises and equipment", 13, "Core", 1),
            ("SITXWHS005", "Participate in safe work practices", 12, "Core", 1),
            ("SITHCCC027", "Prepare dishes using basic methods of cookery", 45, "Core", 1),
            ("SITXINV006", "Receive, store and maintain stock", 20, "Core", 1),
            ("SITHCCC023", "Use food preparation equipment", 25, "Core", 1),
            ("SITXFSA005", "Use hygienic practices for food safety", 15, "Core", 1),
            ("SITHCCC026", "Package prepared foodstuffs", 15, "Elective", 1),
            ("SITHCCC025", "Prepare and present sandwiches", 10, "Elective", 1),
            ("SITHCCC024", "Prepare and present simple dishes", 25, "Elective", 1),
            ("SITHCCC034", "Work effectively in a commercial kitchen", 60, "Core", 2),
            ("SITHCCC028", "Prepare appetisers and salads", 25, "Elective", 2),
            ("SITHCCC029", "Prepare stocks, sauces and soups", 35, "Elective", 2),
            ("SITHCCC030", "Prepare vegetable, fruit, eggs and farinaceous dishes", 50, "Elective", 2),
        ],
    },
    {
        "code": "SHB20216", "campus": "Geelong City", "day": "Wednesday", "session": "PM", "scored": None,
        "cohort": (18, 0),                     # a one-year program: everyone is in their first year
        "units": [
            ("SHBXIND002", "Communicate as part of a salon team", 30, "Core", 1),
            ("SHBXIND001", "Comply with organisational requirements within a personal services environment", 45, "Core", 1),
            ("SHBXCCS001", "Conduct salon financial transactions", 25, "Core", 1),
            ("BSBWHS201", "Contribute to health and safety of self and others", 20, "Core", 1),
            ("SHBHDES001", "Dry hair to shape", 40, "Core", 1),
            ("SHBXCCS003", "Greet and prepare clients for salon services", 10, "Core", 1),
            ("SHBHIND001", "Maintain and organise tools, equipment and work areas", 20, "Core", 1),
            ("SHBHBAS001", "Provide shampoo and basin services", 40, "Core", 1),
            ("SHBHDES002", "Braid hair", 30, "Elective", 1),
            ("SIRRINV001", "Receive and handle retail stock", 35, "Elective", 1),
            ("SHBXCCS004", "Recommend products and services", 20, "Elective", 1),
            ("SHBHIND002", "Research and use hairdressing industry information", 15, "Elective", 1),
        ],
    },
    {
        "code": "SHB30121", "campus": "Geelong City", "day": "Friday", "session": "AM", "scored": None,
        "cohort": (17, 13),
        "units": [
            ("SHBXWHS003", "Apply safe hygiene, health and work practices", 40, "Core", 1),
            ("SHBBMUP009", "Design and apply make-up", 45, "Core", 1),
            ("SHBBFAS004", "Provide lash and brow services", 30, "Core", 1),
            ("SHBBRES003", "Research and apply beauty industry information", 20, "Core", 1),
            ("SIRXSLS001", "Sell to the retail customer", 20, "Core", 1),
            ("SHBXCCS009", "Greet and prepare clients for salon services", 10, "Elective", 1),
            ("SHBBCCS005", "Advise on beauty products and services", 30, "Core", 2),
            ("SHBBBOS007", "Apply cosmetic tanning products", 20, "Core", 2),
            ("SHBBMUP008", "Apply eyelash extensions", 40, "Elective", 2),
            ("SHBBINF002", "Maintain infection control standards", 75, "Elective", 2),
        ],
    },
    {
        "code": "HLT33021", "campus": "Geelong City", "day": "Monday", "session": "AM", "scored": None,
        "cohort": (16, 12),
        "units": [
            ("HLTINF006", "Apply basic principles and practices of infection prevention and control", 35, "Core", 1),
            ("CHCCOM005", "Communicate and work in health or community services", 30, "Core", 1),
            ("HLTWHS001", "Participate in workplace health and safety", 20, "Core", 1),
            ("CHCDIV001", "Work with diverse people", 40, "Core", 1),
            ("CHCCCS002", "Assist with movement", 25, "Elective", 1),
            ("HLTAID011", "Provide First Aid", 18, "Elective", 1),
            ("CHCCCS020", "Respond effectively to behaviours of concern", 20, "Elective", 1),
            ("BSBMED301", "Interpret and apply medical terminology appropriately", 60, "Core", 2),
            ("HLTAAP001", "Recognise healthy body systems", 70, "Elective", 2),
        ],
    },
]

# Invented names. Common given names and surnames, shuffled into pairs, so any match with a real person is chance.
FIRST_NAMES = [
    "Aiden", "Amelia", "Archie", "Ava", "Beau", "Bella", "Blake", "Brodie", "Charlotte", "Chloe", "Cooper", "Daisy",
    "Darcy", "Ella", "Ethan", "Evie", "Finn", "Georgia", "Grace", "Harper", "Harvey", "Hudson", "Isla", "Isabelle",
    "Jack", "Jasper", "Jesse", "Kai", "Lachlan", "Lily", "Lucas", "Mackenzie", "Matilda", "Mia", "Mitchell", "Nate",
    "Olivia", "Oscar", "Phoebe", "Riley", "Ruby", "Sienna", "Sophie", "Tahlia", "Tom", "Tyler", "Willow", "Xavier",
    "Zara", "Zac", "Ahmed", "Aarav", "Mei", "Linh", "Nikos", "Priya", "Sione", "Tane", "Yusuf", "Ines",
]
SURNAMES = [
    "Anderson", "Baker", "Bennett", "Brown", "Campbell", "Carter", "Clarke", "Collins", "Cooper", "Davies", "Edwards",
    "Evans", "Fraser", "Gibson", "Graham", "Green", "Hall", "Harrison", "Hughes", "Jenkins", "Johnson", "Kelly", "King",
    "Lawson", "Lee", "Marshall", "Martin", "Mitchell", "Morgan", "Murphy", "Nelson", "Nguyen", "O'Brien", "Parker",
    "Patel", "Phillips", "Reid", "Roberts", "Robinson", "Rogers", "Russell", "Scott", "Simpson", "Singh", "Smith",
    "Stewart", "Sullivan", "Taylor", "Thompson", "Turner", "Walker", "Watson", "White", "Williams", "Wilson", "Wright",
    "Young", "Papadopoulos", "Rossi", "Tran", "Hassan", "Kaur", "Fonoti", "Moana", "Costa", "Vella", "Dimitriou",
]
