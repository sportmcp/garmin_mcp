"""Release notes shown on /changelog (newest first).

Version = whole number, incremented by 1 on every commit; keep it equal to
mcp_fitness.VERSION and add a new entry at the top of CHANGELOG each time.
"""

CHANGELOG = [
    {
        "version": 5,
        "date": "2026-12-02",
        "title": "Sauvegarde téléchargeable",
        "items": [
            ("Nouveau", "Page Utilisateurs (admin) : téléchargement de la base SQLite, ou d'une sauvegarde complète .zip (base + jetons Garmin)."),
            ("Corrigé", "Volume persistant : montage sur /data (les données survivent aux déploiements)."),
        ],
    },
    {
        "version": 4,
        "date": "2026-12-02",
        "title": "Configuration LLM et statistiques",
        "items": [
            ("Changé", "Le menu « Claude » devient « Configuration LLM » : un bloc par assistant (Claude, Gemini, ChatGPT, puis Cursor, VS Code et les autres par ordre alphabétique)."),
            ("Nouveau", "Statistiques par utilisateur (page Utilisateurs) : compte Garmin connecté, LLM détectés, heure de dernière utilisation, dernière connexion web."),
            ("Nouveau", "Chaque bloc LLM indique s'il est connecté et sa dernière utilisation."),
        ],
    },
    {
        "version": 3,
        "date": "2026-12-02",
        "title": "Service web multi-utilisateurs",
        "items": [
            ("Nouveau", "Service web pour Coolify : page de connexion, et création du compte administrateur au premier lancement."),
            ("Nouveau", "Gestion des utilisateurs : création, mot de passe défini ou temporaire, réinitialisation, droits administrateur, suppression."),
            ("Nouveau", "Chaque utilisateur connecte son propre compte Garmin depuis le navigateur (MFA géré), ou importe un jeton généré avec garmin-mcp-auth."),
            ("Nouveau", "Accès des assistants : OAuth (Claude Code, claude.ai, ChatGPT…) ou jeton personnel révocable."),
            ("Nouveau", "Instructions de connexion pour Claude, ChatGPT, Gemini CLI, Cursor et autres clients MCP."),
            ("Nouveau", "Téléchargement de fichiers : les activités et parcours (GPX, TCX, CSV, FIT) sont renvoyés à l'assistant, avec un lien temporaire d'une heure."),
            ("Changé", "download_activity_file renvoie le GPX par défaut ; set_fit_download_dir est retiré (inutile sur un serveur distant)."),
            ("Technique", "Tout le code web est dans le paquet mcp_fitness : les sources upstream ne sont pas modifiées."),
        ],
    },
]
