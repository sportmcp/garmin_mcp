"""Release notes shown on /changelog (newest first).

Version = whole number, incremented by 1 on every commit; keep it equal to
mcp_fitness.VERSION and add a new entry at the top of CHANGELOG each time.
"""

CHANGELOG = [
    {
        "version": 33,
        "date": "2026-12-24",
        "title": "Dernières activités Strava",
        "items": [("New", "L’outil list_strava_activities liste les dernières activités de ton compte Strava. Il retourne jusqu’à 10 activités par défaut et accepte une limite de 1 à 50.")],
    },
    {
        "version": 32,
        "date": "2026-12-22",
        "title": "Recherche Garmin et Strava",
        "items": [("New", "Recherche par date, dernière activité ou identifiant Garmin, avec analyse des étapes multisports.")],
    },
    {
        "version": 31,
        "date": "2026-12-22",
        "title": "Enregistrement Strava",
        "items": [("Fix", "Ciblage du bouton de sauvegarde de l’activité et attente du menu de visibilité.")],
    },
    {
        "version": 30,
        "date": "2026-12-22",
        "title": "Visibilité Strava",
        "items": [("Fix", "Lecture et sélection de la visibilité des activités dans le menu déroulant Strava.")],
    },
    {
        "version": 29,
        "date": "2026-12-22",
        "title": "Description Strava",
        "items": [("Fix", "Détection du champ de description qui prend en charge les mentions.")],
    },
    {
        "version": 28,
        "date": "2026-12-22",
        "title": "Lecture des activités Strava",
        "items": [("Fix", "Lecture partielle des champs disponibles et diagnostic des erreurs de chargement.")],
    },
    {
        "version": 27,
        "date": "2026-12-22",
        "title": "Isolation de Strava",
        "items": [("New", "Chromium fonctionne dans un conteneur dédié, avec un profil séparé des données Garmin.")],
    },
    {
        "version": 26,
        "date": "2026-12-22",
        "title": "Strava · Docker",
        "items": [("Fix", "Retrait de la dépendance libnode115 de l’image web en conservant le client noVNC.")],
    },
    {
        "version": 25,
        "date": "2026-12-21",
        "title": "Strava",
        "items": [("New", "Connexion Strava depuis le site et modification des activités par le premier administrateur.")],
    },
    {
        "version": 24,
        "date": "2026-12-06",
        "title": "Backup to S3",
        "items": [
            ("New", "New: an Administration → Backup page sends the database (and, optionally, the Garmin tokens) as a .zip to any S3-compatible bucket such as Garage, on a schedule or on demand, with a connection test, retention of the last N backups and the status of the last run. The manual downloads moved to the same page."),
        ],
    },
    {
        "version": 23,
        "date": "2026-12-03",
        "title": "Strava removed",
        "items": [
            ("Removed", "The Strava integration (page, strava_* tools, stored tokens) is gone: Strava's API now requires a paid subscription. Stored Strava tokens are deleted from the database."),
        ],
    },
    {
        "version": 22,
        "date": "2026-12-03",
        "title": "Strava via stravalib",
        "items": [
            ("Changed", "Strava now uses the stravalib library instead of hand-written API calls. The strava_update_activity tool no longer has a visibility option: the Strava API cannot change an activity's visibility, so do it in the Strava app. It still renames, sets or appends notes, and hides from the home feed. No need to reconnect."),
        ],
    },
    {
        "version": 21,
        "date": "2026-12-03",
        "title": "Edit Strava activities",
        "items": [
            ("New", "New strava_update_activity tool: rename an activity, set or append its notes, change its visibility or hide it from the home feed. Strava does not document visibility changes, so the answer says which fields Strava did not apply. It needs the new write permission: reconnect Strava once. It is a “Modify” tool, so the Permissions page can turn it off."),
        ],
    },
    {
        "version": 20,
        "date": "2026-12-03",
        "title": "Strava (read-only)",
        "items": [
            ("New", "New optional Strava connection: when STRAVA_CLIENT_ID and STRAVA_CLIENT_SECRET are set, a Strava page lets you link your account and eight read-only strava_* tools (profile, stats, activities, laps, zones, streams, gear) become available. They follow the Permissions page."),
        ],
    },
    {
        "version": 19,
        "date": "2026-12-03",
        "title": "Header always on one line",
        "items": [
            ("Fixed", "The top menu no longer wraps onto two lines on desktop widths; the user name and language switch (still in the footer) are hidden on narrower windows, and the menu moves to a second row below 1000 px."),
        ],
    },
    {
        "version": 18,
        "date": "2026-12-03",
        "title": "Tool permissions",
        "items": [
            ("New", "New “Permissions” page: allow or deny whole categories (read, write, modify, delete) or single tools. Denied tools stay listed but answer with a link to the page. Deleting is denied by default."),
        ],
    },
    {
        "version": 17,
        "date": "2026-12-03",
        "title": "Mistral (Le Chat) added",
        "items": [
            ("New", "LLM setup: new Mistral (Le Chat) block with step-by-step instructions and screenshots; Mistral usage is detected and counted like the other assistants."),
        ],
    },
    {
        "version": 16,
        "date": "2026-12-03",
        "title": "ChatGPT guide screenshots",
        "items": [
            ("New", "The ChatGPT instructions now come with four screenshots and follow the current ChatGPT wording (Plugins → Add custom MCP server)."),
        ],
    },
    {
        "version": 15,
        "date": "2026-12-03",
        "title": "Gemini web: limitation noted",
        "items": [
            ("Changed", "LLM setup: the Gemini block now states that Gemini web cannot add MCP servers; only the business versions can. Gemini CLI remains the option for individuals."),
        ],
    },
    {
        "version": 14,
        "date": "2026-12-03",
        "title": "Screenshots and icon now load",
        "items": [
            ("Fixed", "The security policy blocked the site's own images: the guide screenshots and the icon were not displayed."),
        ],
    },
    {
        "version": 13,
        "date": "2026-12-03",
        "title": "Token generation moved next to where it is needed",
        "items": [
            ("Changed", "LLM setup: the token is no longer a separate card; a “Generate a token” button sits next to each example that needs one (Claude Code, Gemini CLI, Cursor, VS Code, other clients)."),
            ("New", "My account now lists your personal tokens (name, creation, last use) and lets you revoke them."),
        ],
    },
    {
        "version": 12,
        "date": "2026-12-03",
        "title": "Claude web guide screenshots",
        "items": [
            ("New", "The Claude web / Desktop instructions now come with four screenshots, and the steps follow the current Claude wording (Plug-ins)."),
        ],
    },
    {
        "version": 11,
        "date": "2026-12-03",
        "title": "Claude web and desktop first",
        "items": [
            ("Changed", "LLM setup: the Claude block now leads with step-by-step instructions for claude.ai and Claude Desktop; Claude Code moves to a collapsible section."),
            ("New", "Optional screenshots: PNG files claude-web-1.png … claude-web-4.png placed in src/mcp_fitness/static/guides appear under each step."),
        ],
    },
    {
        "version": 10,
        "date": "2026-12-03",
        "title": "Site icon",
        "items": [
            ("New", "The site now serves its own icon (/favicon.ico, /favicon.svg) and declares it in the MCP server information, so assistants show it instead of a generic one."),
        ],
    },
    {
        "version": 9,
        "date": "2026-12-02",
        "title": "Tokens first on the LLM setup page",
        "items": [
            ("Changed", "LLM setup page: token creation is now at the top."),
            ("New", "A freshly created token is inserted directly into every example to copy."),
        ],
    },
    {
        "version": 8,
        "date": "2026-12-02",
        "title": "One LLM block per row",
        "items": [
            ("Changed", "LLM setup page: one assistant block per row for easier reading."),
        ],
    },
    {
        "version": 7,
        "date": "2026-12-02",
        "title": "Menu layout fix",
        "items": [
            ("Fixed", "The navigation menu no longer wraps onto two lines in French."),
        ],
    },
    {
        "version": 6,
        "date": "2026-12-02",
        "title": "English interface and language selector",
        "items": [
            ("Changed", "The “Users” menu is now “Administration”."),
            ("Changed", "The site is now in English by default."),
            ("New", "Language selector (English / Français) in the header; the default follows the browser language, with English as fallback."),
        ],
    },
    {
        "version": 5,
        "date": "2026-12-02",
        "title": "Downloadable backup",
        "items": [
            ("New", "Administration page: download the SQLite database, or a full .zip backup (database + Garmin tokens)."),
            ("Fixed", "Persistent volume: mounted on /data (data survives deployments)."),
        ],
    },
    {
        "version": 4,
        "date": "2026-12-02",
        "title": "LLM setup and statistics",
        "items": [
            ("Changed", "The “Claude” menu becomes “LLM setup”: one block per assistant (Claude, Gemini, ChatGPT, then Cursor, VS Code and others alphabetically)."),
            ("New", "Per-user statistics (Users page): Garmin account connected, detected LLMs, last use time, last web sign-in."),
            ("New", "Each LLM block shows whether it is connected and its last use."),
        ],
    },
    {
        "version": 3,
        "date": "2026-12-02",
        "title": "Multi-user web service",
        "items": [
            ("New", "Web service for Coolify: sign-in page, and administrator account creation on first launch."),
            ("New", "User management: creation, chosen or temporary password, reset, administrator rights, deletion."),
            ("New", "Each user connects their own Garmin account from the browser (MFA supported), or imports a token generated with garmin-mcp-auth."),
            ("New", "Assistant access: OAuth (Claude Code, claude.ai, ChatGPT…) or a revocable personal token."),
            ("New", "Connection instructions for Claude, ChatGPT, Gemini CLI, Cursor and other MCP clients."),
            ("New", "File download: activities and courses (GPX, TCX, CSV, FIT) are returned to the assistant, with a one-hour temporary link."),
            ("Changed", "download_activity_file returns GPX by default; set_fit_download_dir is removed (useless on a remote server)."),
            ("Technical", "All web code lives in the mcp_fitness package: upstream sources are not modified."),
        ],
    },
]
