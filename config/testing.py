TESTING = True
DEBUG = False
WTF_CSRF_ENABLED = False

# Dedicated test database (never use production 'thanados')
DATABASE_NAME = 'thanados_test'
DATABASE_USER = 'openatlas'
DATABASE_HOST = 'localhost'
DATABASE_PORT = 5432
DATABASE_PASS = 'openatlas'

SECRET_KEY = 'thanados-test-secret-key'
API_FILE_DISPLAY = 'https://thanados.openatlas.eu/api/display/'

# Curated 10-site subset (~65 graves total) covering all admin & analytical use cases
TEST_SITE_IDS = [
    119152,  # Thunau Burial Mounds (KNN, Site-Polygon, Human Remains, Dateien, Age)
    46889,   # Wien Mariahilfergürtel (KNN, Bestattungen, Funde, öffentliche Datei 184805)
    50495,   # Gnadendorf (Radiokarbon single + multi -> echtes IOSACAL)
    174817,  # Brezje, Novo mesto (0 Gräber, keine Koordinaten/Dates/GeoNames/Refs)
    47385,   # Ordning (gravedeg / Grab-Orientierung)
    279795,  # Weiden am See (Body height -> chart_bodyheight)
    125164,  # Stotzing (Dimensions > Height -> sexgravedepth)
    141276,  # Krems Schmidgasse (Cremation / Brandbestattung)
    280622,  # St. Ulrich (model.rights_holder_file)
    208359,  # Runder Berg (Dateien ohne Bibliographie-Referenz)
]
