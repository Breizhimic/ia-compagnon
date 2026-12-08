"""SQLite : log brut de tous les messages.

C'est LA source de verite du projet (cf. suivi de projet). Rien n'est jamais
modifie ni supprime ici : tous les index futurs (vectoriel, faits extraits,
resumes) seront des derives reconstructibles a partir de cette table.

L'id auto-incremente sert aussi de curseur de synchronisation entre appareils :
un client reconnecte demande "tout ce qui a un id > N".
"""

import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import config

_lock = threading.Lock()
_conn: sqlite3.Connection | None = None

SCHEMA_VERSION = 4

_SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    role            TEXT NOT NULL,
    content         TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    client_id       TEXT,
    client_msg_id   TEXT,
    persona_version TEXT,
    model           TEXT,
    -- 1 quand le message est parti a l'initiative de Christina
    proactif        INTEGER NOT NULL DEFAULT 0,
    -- photo ou video jointe, cf. table medias
    media_id        INTEGER,
    -- le message auquel l'utilisateur repond, comme sur une messagerie
    reply_to        INTEGER
);

CREATE INDEX IF NOT EXISTS idx_messages_created ON messages(created_at);

CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_client_msg
    ON messages(client_msg_id) WHERE client_msg_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Faits appris sur l'utilisateur. Index derive du log brut : entierement
-- reconstructible en rejouant l'extraction sur les messages.
CREATE TABLE IF NOT EXISTS facts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    content       TEXT NOT NULL,
    -- 'ewen' : ce qu'elle sait de lui. 'christina' : ses propres gouts.
    -- Les siens vivent ici plutot que dans la persona, pour qu'ils soient
    -- aussi stables que ses souvenirs et puissent s'enrichir au fil des
    -- conversations.
    sujet         TEXT NOT NULL DEFAULT 'ewen',
    kind          TEXT NOT NULL DEFAULT 'autre',
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    source_msg_id INTEGER,
    -- date ISO pour les evenements a venir ou passes, sinon NULL.
    -- C'est ce qui permet le suivi proactif ("l'entretien de mardi").
    event_date    TEXT,
    active        INTEGER NOT NULL DEFAULT 1,
    -- 1 si l'utilisateur a corrige ou valide le fait a la main : l'extraction
    -- automatique ne doit plus le desactiver toute seule.
    verrouille    INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_facts_active ON facts(active);
CREATE INDEX IF NOT EXISTS idx_facts_event ON facts(event_date)
    WHERE event_date IS NOT NULL;

-- Journal de TOUTES les decisions de proactivite, y compris les non-envois.
-- Sans ca, le comportement se devine au lieu de se regler.
CREATE TABLE IF NOT EXISTS proactive_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at  TEXT NOT NULL,
    ecrit       INTEGER NOT NULL,
    declencheur TEXT,
    raison      TEXT,
    msg_id      INTEGER
);

CREATE INDEX IF NOT EXISTS idx_proactive_created ON proactive_log(created_at);

-- Photos et videos. La description est produite une fois par le modele
-- vision puis conservee : l'historique reste du texte, donc un media reste
-- evocable des mois plus tard sans relancer la vision.
CREATE TABLE IF NOT EXISTS medias (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    fichier     TEXT NOT NULL,
    kind        TEXT NOT NULL,
    mime        TEXT,
    taille      INTEGER,
    description TEXT,
    etat        TEXT NOT NULL DEFAULT 'en_cours',
    erreur      TEXT,
    msg_id      INTEGER,
    created_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_medias_msg ON medias(msg_id);

CREATE TABLE IF NOT EXISTS push_subscriptions (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    endpoint   TEXT NOT NULL UNIQUE,
    p256dh     TEXT NOT NULL,
    auth       TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_ok_at TEXT,
    -- Meme identifiant que celui envoye a l'ouverture du WebSocket. C'est ce
    -- qui permet de ne PAS notifier un appareil qui a deja la conversation
    -- sous les yeux.
    client_id  TEXT
);

-- Recherche plein texte sur l'archive. A l'echelle d'un seul utilisateur,
-- FTS5 suffit : les faits actifs tiennent dans le contexte, la recherche ne
-- sert qu'a retrouver un vieil echange precis. Un index vectoriel reste
-- ajoutable plus tard sans toucher a la source de verite.
CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
    content, content='messages', content_rowid='id'
);

CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
    INSERT INTO messages_fts(rowid, content) VALUES (new.id, new.content);
END;

CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, content)
        VALUES('delete', old.id, old.content);
END;

CREATE TRIGGER IF NOT EXISTS messages_au AFTER UPDATE ON messages BEGIN
    INSERT INTO messages_fts(messages_fts, rowid, content)
        VALUES('delete', old.id, old.content);
    INSERT INTO messages_fts(rowid, content) VALUES (new.id, new.content);
END;
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def init() -> None:
    global _conn
    Path(config.DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    _conn = sqlite3.connect(config.DB_PATH, check_same_thread=False)
    _conn.row_factory = sqlite3.Row
    with _lock:
        # WAL : permet la lecture pendant l'ecriture, et rend la sauvegarde
        # a chaud (scripts/backup.py) sure.
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.execute("PRAGMA synchronous=NORMAL")
        _conn.execute("PRAGMA foreign_keys=ON")
        _migrer_colonnes()
        _conn.executescript(_SCHEMA)
        _conn.execute(
            "INSERT INTO meta(key, value) VALUES('schema_version', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(SCHEMA_VERSION),),
        )
        _conn.commit()


def _migrer_colonnes() -> None:
    """Ajoute les colonnes manquantes sur une base creee par un schema plus
    ancien : CREATE TABLE IF NOT EXISTS ne les ajouterait pas."""
    tables = {
        r["name"]
        for r in _conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    if "messages" not in tables:
        return
    colonnes = {r["name"] for r in _conn.execute("PRAGMA table_info(messages)")}
    if "proactif" not in colonnes:
        _conn.execute(
            "ALTER TABLE messages ADD COLUMN proactif INTEGER NOT NULL DEFAULT 0"
        )
    if "media_id" not in colonnes:
        _conn.execute("ALTER TABLE messages ADD COLUMN media_id INTEGER")
    if "reply_to" not in colonnes:
        # Le message auquel l'utilisateur repond, comme sur une messagerie.
        _conn.execute("ALTER TABLE messages ADD COLUMN reply_to INTEGER")

    if "push_subscriptions" in tables:
        colonnes = {
            r["name"] for r in _conn.execute("PRAGMA table_info(push_subscriptions)")
        }
        if "client_id" not in colonnes:
            _conn.execute(
                "ALTER TABLE push_subscriptions ADD COLUMN client_id TEXT"
            )

    if "facts" in tables:
        cf = {r["name"] for r in _conn.execute("PRAGMA table_info(facts)")}
        if "sujet" not in cf:
            _conn.execute(
                "ALTER TABLE facts ADD COLUMN sujet TEXT NOT NULL DEFAULT 'ewen'"
            )


def close() -> None:
    global _conn
    if _conn is not None:
        with _lock:
            _conn.close()
        _conn = None


def _rows_to_dicts(rows) -> list[dict]:
    return [dict(r) for r in rows]


def add_message(
    role: str,
    content: str,
    client_id: str | None = None,
    client_msg_id: str | None = None,
    persona_version: str | None = None,
    model: str | None = None,
    proactif: bool = False,
    media_id: int | None = None,
    reply_to: int | None = None,
) -> dict:
    """Insere un message et le retourne complet (avec son id)."""
    created_at = now_iso()
    with _lock:
        cite = None
        if reply_to:
            cite = _conn.execute(
                "SELECT role, substr(content, 1, 200) AS content FROM messages WHERE id = ?",
                (reply_to,),
            ).fetchone()
            if cite is None:
                reply_to = None
        cur = _conn.execute(
            "INSERT INTO messages"
            "(role, content, created_at, client_id, client_msg_id, persona_version,"
            " model, proactif, media_id, reply_to) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                role, content, created_at, client_id, client_msg_id,
                persona_version, model, 1 if proactif else 0, media_id, reply_to,
            ),
        )
        _conn.commit()
        msg_id = cur.lastrowid
    media = get_media(media_id) if media_id else None
    return {
        "reply_to": reply_to,
        "reply_to_content": cite["content"] if cite else None,
        "reply_to_role": cite["role"] if cite else None,
        "id": msg_id,
        "role": role,
        "content": content,
        "created_at": created_at,
        "client_id": client_id,
        "client_msg_id": client_msg_id,
        "persona_version": persona_version,
        "model": model,
        "proactif": 1 if proactif else 0,
        "media_id": media_id,
        "media_kind": media["kind"] if media else None,
    }


def find_by_client_msg_id(client_msg_id: str) -> dict | None:
    """Anti-doublon : un client qui rejoue un envoi apres reconnexion."""
    with _lock:
        row = _conn.execute(
            "SELECT * FROM messages WHERE client_msg_id = ?", (client_msg_id,)
        ).fetchone()
    return dict(row) if row else None


def set_content(msg_id: int, content: str) -> None:
    """Fixe le contenu final d'un message assistant apres le streaming."""
    with _lock:
        _conn.execute("UPDATE messages SET content = ? WHERE id = ?", (content, msg_id))
        _conn.commit()


def delete_message(msg_id: int) -> None:
    """Utilise uniquement pour nettoyer une generation avortee (contenu vide)."""
    with _lock:
        _conn.execute("DELETE FROM messages WHERE id = ?", (msg_id,))
        _conn.commit()


def get_after(after_id: int, limit: int = 500) -> list[dict]:
    """Coeur de la synchro multi-appareils."""
    with _lock:
        rows = _conn.execute(
            "SELECT m.*, (SELECT kind FROM medias WHERE id = m.media_id) AS media_kind, "
            "(SELECT substr(r.content, 1, 200) FROM messages r WHERE r.id = m.reply_to) AS reply_to_content, "
            "(SELECT r.role FROM messages r WHERE r.id = m.reply_to) AS reply_to_role "
            "FROM messages m WHERE m.id > ? AND (m.content != '' OR m.media_id IS NOT NULL) "
            "ORDER BY m.id ASC LIMIT ?",
            (after_id, limit),
        ).fetchall()
    return _rows_to_dicts(rows)


def get_recent(limit: int) -> list[dict]:
    """Les N derniers messages, dans l'ordre chronologique."""
    with _lock:
        rows = _conn.execute(
            "SELECT m.*, (SELECT kind FROM medias WHERE id = m.media_id) AS media_kind, "
            "(SELECT description FROM medias WHERE id = m.media_id) AS media_description, "
            "(SELECT substr(r.content, 1, 200) FROM messages r WHERE r.id = m.reply_to) AS reply_to_content, "
            "(SELECT r.role FROM messages r WHERE r.id = m.reply_to) AS reply_to_role "
            "FROM messages m WHERE m.content != '' OR m.media_id IS NOT NULL "
            "ORDER BY m.id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return _rows_to_dicts(rows)[::-1]


def max_id() -> int:
    with _lock:
        row = _conn.execute("SELECT COALESCE(MAX(id), 0) AS m FROM messages").fetchone()
    return row["m"]


def count() -> int:
    with _lock:
        row = _conn.execute("SELECT COUNT(*) AS c FROM messages").fetchone()
    return row["c"]


def last_message_at() -> datetime | None:
    """Horodatage du dernier message, pour la conscience du temps."""
    with _lock:
        row = _conn.execute(
            "SELECT created_at FROM messages WHERE content != '' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    if not row:
        return None
    return datetime.fromisoformat(row["created_at"])


def last_user_message_at() -> datetime | None:
    """Dernier message de l'utilisateur. Sert au backoff : si Christina a ecrit et qu'il
    n'a pas repondu, elle ne doit pas insister."""
    with _lock:
        row = _conn.execute(
            "SELECT created_at FROM messages "
            "WHERE role = 'user' AND content != '' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    return datetime.fromisoformat(row["created_at"]) if row else None


def search_messages(query: str, limit: int = 20) -> list[dict]:
    """Recherche plein texte dans l'archive (FTS5)."""
    if not query.strip():
        return []
    with _lock:
        try:
            rows = _conn.execute(
                "SELECT m.* FROM messages_fts f JOIN messages m ON m.id = f.rowid "
                "WHERE messages_fts MATCH ? ORDER BY rank LIMIT ?",
                (query, limit),
            ).fetchall()
        except sqlite3.OperationalError:
            # Requete FTS mal formee (guillemets, operateurs) : on ne casse pas
            # le tour de conversation pour ca.
            return []
    return _rows_to_dicts(rows)


# --------------------------------------------------------------------------
# Faits appris sur l'utilisateur
# --------------------------------------------------------------------------

def add_fact(
    content: str,
    kind: str = "autre",
    source_msg_id: int | None = None,
    event_date: str | None = None,
    sujet: str = "ewen",
    verrouille: bool = False,
) -> dict:
    ts = now_iso()
    with _lock:
        cur = _conn.execute(
            "INSERT INTO facts"
            "(content, sujet, kind, created_at, updated_at, source_msg_id,"
            " event_date, verrouille) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (content, sujet, kind, ts, ts, source_msg_id, event_date,
             1 if verrouille else 0),
        )
        _conn.commit()
        fid = cur.lastrowid
    return {
        "id": fid, "content": content, "sujet": sujet, "kind": kind,
        "created_at": ts, "updated_at": ts, "source_msg_id": source_msg_id,
        "event_date": event_date, "active": 1,
        "verrouille": 1 if verrouille else 0,
    }


def get_facts(
    active_only: bool = True, limit: int = 500, sujet: str | None = "ewen"
) -> list[dict]:
    """sujet=None pour tout recuperer, sinon 'ewen' ou 'christina'."""
    conditions, params = [], []
    if active_only:
        conditions.append("active = 1")
    if sujet is not None:
        conditions.append("sujet = ?")
        params.append(sujet)
    sql = "SELECT * FROM facts"
    if conditions:
        sql += " WHERE " + " AND ".join(conditions)
    sql += " ORDER BY updated_at DESC LIMIT ?"
    params.append(limit)
    with _lock:
        rows = _conn.execute(sql, params).fetchall()
    return _rows_to_dicts(rows)


def get_fact(fact_id: int) -> dict | None:
    with _lock:
        row = _conn.execute("SELECT * FROM facts WHERE id = ?", (fact_id,)).fetchone()
    return dict(row) if row else None


def fact_contents(active_only: bool = True) -> set[str]:
    """Contenus normalises, pour eviter de reenregistrer un fait deja connu."""
    return {
        f["content"].strip().lower()
        for f in get_facts(active_only, limit=1000, sujet=None)
    }


def update_fact(
    fact_id: int,
    content: str | None = None,
    active: bool | None = None,
    verrouille: bool | None = None,
) -> dict | None:
    champs, valeurs = [], []
    if content is not None:
        champs.append("content = ?")
        valeurs.append(content)
    if active is not None:
        champs.append("active = ?")
        valeurs.append(1 if active else 0)
    if verrouille is not None:
        champs.append("verrouille = ?")
        valeurs.append(1 if verrouille else 0)
    if not champs:
        return get_fact(fact_id)
    champs.append("updated_at = ?")
    valeurs.append(now_iso())
    valeurs.append(fact_id)
    with _lock:
        _conn.execute(f"UPDATE facts SET {', '.join(champs)} WHERE id = ?", valeurs)
        _conn.commit()
    return get_fact(fact_id)


def evenements_proches(jours_avant: int = 7, jours_apres: int = 3) -> list[dict]:
    """Evenements dates dans une fenetre autour d'aujourd'hui."""
    # Jour local : en UTC, entre minuit et deux heures, « aujourd'hui » etait
    # encore la veille.
    aujourdhui = datetime.now().astimezone().date()
    debut = (aujourdhui - timedelta(days=jours_apres)).isoformat()
    fin = (aujourdhui + timedelta(days=jours_avant)).isoformat()
    with _lock:
        rows = _conn.execute(
            "SELECT * FROM facts WHERE active = 1 AND event_date IS NOT NULL "
            "AND event_date BETWEEN ? AND ? ORDER BY event_date",
            (debut, fin),
        ).fetchall()
    return _rows_to_dicts(rows)


# --------------------------------------------------------------------------
# Journal de proactivite
# --------------------------------------------------------------------------

def log_proactive(
    ecrit: bool,
    declencheur: str | None = None,
    raison: str | None = None,
    msg_id: int | None = None,
) -> None:
    with _lock:
        _conn.execute(
            "INSERT INTO proactive_log(created_at, ecrit, declencheur, raison, msg_id) "
            "VALUES (?, ?, ?, ?, ?)",
            (now_iso(), 1 if ecrit else 0, declencheur, raison, msg_id),
        )
        _conn.commit()


def proactive_envoyes_depuis(depuis_iso: str) -> int:
    with _lock:
        row = _conn.execute(
            "SELECT COUNT(*) AS c FROM proactive_log WHERE ecrit = 1 AND created_at >= ?",
            (depuis_iso,),
        ).fetchone()
    return row["c"]


def dernier_proactif_envoye() -> dict | None:
    with _lock:
        row = _conn.execute(
            "SELECT * FROM proactive_log WHERE ecrit = 1 ORDER BY id DESC LIMIT 1"
        ).fetchone()
    return dict(row) if row else None


def proactifs_sans_reponse() -> int:
    """Messages spontanes envoyes depuis son dernier message a lui.

    Compte en SQL sur tout le journal. L'ancien calcul parcourait les vingt
    dernieres entrees, non-envois compris : un tour toutes les demi-heures,
    c'est dix heures de journal. Ses propres « on se tait » repoussaient les
    envois hors de la fenetre, le compteur retombait a un, et elle reecrivait —
    treize messages sans reponse d'affilee, du 26/09 au 01/10, pour un plafond
    de deux."""
    with _lock:
        row = _conn.execute(
            "SELECT COUNT(*) AS c FROM proactive_log WHERE ecrit = 1 AND created_at > "
            "COALESCE((SELECT MAX(created_at) FROM messages WHERE role = 'user'), '')"
        ).fetchone()
    return row["c"]


def envois_spontanes_depuis(depuis_iso: str) -> list[dict]:
    """Ses messages spontanes envoyes depuis cette date, avec leur
    declencheur, du plus ancien au plus recent."""
    with _lock:
        rows = _conn.execute(
            "SELECT m.id, m.created_at, m.content, p.declencheur "
            "FROM proactive_log p JOIN messages m ON m.id = p.msg_id "
            "WHERE p.ecrit = 1 AND m.created_at >= ? ORDER BY m.id",
            (depuis_iso,),
        ).fetchall()
    return _rows_to_dicts(rows)


def messages_depuis(depuis_iso: str) -> list[dict]:
    """Toute la conversation depuis cette date, du plus ancien au plus recent."""
    with _lock:
        rows = _conn.execute(
            "SELECT id, created_at, role, content, proactif, reply_to FROM messages "
            "WHERE created_at >= ? AND content != '' ORDER BY id",
            (depuis_iso,),
        ).fetchall()
    return _rows_to_dicts(rows)


def journal_proactif(limit: int = 50) -> list[dict]:
    with _lock:
        rows = _conn.execute(
            "SELECT * FROM proactive_log ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return _rows_to_dicts(rows)


# --------------------------------------------------------------------------
# Medias
# --------------------------------------------------------------------------

def add_media(fichier: str, kind: str, mime: str | None, taille: int) -> dict:
    with _lock:
        cur = _conn.execute(
            "INSERT INTO medias(fichier, kind, mime, taille, etat, created_at) "
            "VALUES (?, ?, ?, ?, 'en_cours', ?)",
            (fichier, kind, mime, taille, now_iso()),
        )
        _conn.commit()
        mid = cur.lastrowid
    return get_media(mid)


def get_media(media_id: int) -> dict | None:
    with _lock:
        row = _conn.execute("SELECT * FROM medias WHERE id = ?", (media_id,)).fetchone()
    return dict(row) if row else None


def set_media_description(media_id: int, description: str) -> None:
    with _lock:
        _conn.execute(
            "UPDATE medias SET description = ?, etat = 'pret', erreur = NULL WHERE id = ?",
            (description, media_id),
        )
        _conn.commit()


def set_media_erreur(media_id: int, erreur: str) -> None:
    with _lock:
        _conn.execute(
            "UPDATE medias SET etat = 'echec', erreur = ? WHERE id = ?",
            (erreur[:500], media_id),
        )
        _conn.commit()


def lier_media(media_id: int, msg_id: int) -> None:
    with _lock:
        _conn.execute("UPDATE medias SET msg_id = ? WHERE id = ?", (msg_id, media_id))
        _conn.commit()


# --------------------------------------------------------------------------
# Abonnements Web Push
# --------------------------------------------------------------------------

def add_subscription(
    endpoint: str, p256dh: str, auth: str, client_id: str | None = None
) -> None:
    with _lock:
        _conn.execute(
            "INSERT INTO push_subscriptions(endpoint, p256dh, auth, created_at, client_id) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT(endpoint) DO UPDATE SET "
            "p256dh = excluded.p256dh, auth = excluded.auth, "
            "client_id = COALESCE(excluded.client_id, push_subscriptions.client_id)",
            (endpoint, p256dh, auth, now_iso(), client_id),
        )
        _conn.commit()


def get_subscriptions() -> list[dict]:
    with _lock:
        rows = _conn.execute("SELECT * FROM push_subscriptions").fetchall()
    return _rows_to_dicts(rows)


def delete_subscription(endpoint: str) -> None:
    with _lock:
        _conn.execute("DELETE FROM push_subscriptions WHERE endpoint = ?", (endpoint,))
        _conn.commit()


def touch_subscription(endpoint: str) -> None:
    with _lock:
        _conn.execute(
            "UPDATE push_subscriptions SET last_ok_at = ? WHERE endpoint = ?",
            (now_iso(), endpoint),
        )
        _conn.commit()
