-- Career Radar — migration 002 (13/12/2026) : réglages, profil, lettres, notifications,
-- pipeline, recherche sans accents, statuts normalisés.
-- À exécuter en propriétaire (ethan) :
--   docker exec -i postgres-force psql -U ethan -d carriere -v ON_ERROR_STOP=1 < migrations/002_ameliorations.sql
BEGIN;

CREATE EXTENSION IF NOT EXISTS unaccent;

-- unaccent() n'est pas IMMUTABLE : enveloppe utilisable dans les expressions de recherche.
CREATE OR REPLACE FUNCTION f_unaccent(text) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE STRICT AS
$$ SELECT public.unaccent('public.unaccent'::regdictionary, $1) $$;

CREATE TABLE IF NOT EXISTS reglages (
    cle TEXT PRIMARY KEY,
    valeur JSONB NOT NULL,
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS profil (
    id SMALLINT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    entete TEXT,
    cv_texte TEXT,
    preferences TEXT,
    exemples_lettres TEXT,
    updated_at TIMESTAMPTZ DEFAULT NOW()
);
INSERT INTO profil (id) VALUES (1) ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS lettres (
    id SERIAL PRIMARY KEY,
    offre_id INTEGER REFERENCES offres(id) ON DELETE CASCADE,
    entreprise_id INTEGER REFERENCES entreprises(id) ON DELETE CASCADE,
    contenu TEXT NOT NULL,
    modele TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_lettres_offre ON lettres (offre_id);
CREATE INDEX IF NOT EXISTS idx_lettres_entreprise ON lettres (entreprise_id);

CREATE TABLE IF NOT EXISTS notif_state (
    cle TEXT PRIMARY KEY,
    last_sent TIMESTAMPTZ,
    data JSONB
);

CREATE TABLE IF NOT EXISTS notif_queue (
    id SERIAL PRIMARY KEY,
    cle TEXT NOT NULL,
    canal VARCHAR(20) NOT NULL,
    payload JSONB NOT NULL,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    sent_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_notif_queue_pending ON notif_queue (sent_at) WHERE sent_at IS NULL;

ALTER TABLE offres ADD COLUMN IF NOT EXISTS raison_score TEXT;
ALTER TABLE offres ADD COLUMN IF NOT EXISTS score_feedback SMALLINT;
ALTER TABLE offres ADD COLUMN IF NOT EXISTS score_feedback_note TEXT;
ALTER TABLE offres ADD COLUMN IF NOT EXISTS urls_alternatives JSONB NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE offres ADD COLUMN IF NOT EXISTS date_entretien TIMESTAMPTZ;
ALTER TABLE offres ADD COLUMN IF NOT EXISTS alerte_prioritaire_at TIMESTAMPTZ;
ALTER TABLE offres ADD COLUMN IF NOT EXISTS statut_change_at TIMESTAMPTZ;
ALTER TABLE entreprises ADD COLUMN IF NOT EXISTS date_entretien TIMESTAMPTZ;

-- Statuts : une seule orthographe par valeur.
UPDATE offres SET statut = 'Ignorée' WHERE statut = 'Ignoré';
UPDATE offres SET statut = 'Expirée' WHERE statut = 'Expiré';
UPDATE offres SET statut = 'Refusée' WHERE statut = 'Refusé';
UPDATE offres SET statut = 'Postulée' WHERE statut IN ('Postulé', 'Contacté', 'Contactée');
UPDATE offres SET statut = 'Accepté' WHERE statut = 'Acceptée';

ALTER TABLE offres DROP CONSTRAINT IF EXISTS offres_statut_check;
ALTER TABLE offres ADD CONSTRAINT offres_statut_check CHECK (statut IN (
    'À voir', 'À postuler', 'Postulée', 'Relancée', 'Entretien', 'En attente',
    'Accepté', 'Refusée', 'Ignorée', 'Expirée'
));
ALTER TABLE entreprises DROP CONSTRAINT IF EXISTS entreprises_statut_check;
ALTER TABLE entreprises ADD CONSTRAINT entreprises_statut_check CHECK (statut IN (
    'Non contactée', 'À contacter', 'Contactée', 'Relancée', 'Entretien',
    'En attente', 'Refus', 'Écartée'
));
ALTER TABLE offres DROP CONSTRAINT IF EXISTS offres_score_feedback_check;
ALTER TABLE offres ADD CONSTRAINT offres_score_feedback_check CHECK (score_feedback IN (-1, 1));

-- Les relances suivent désormais le délai réglable (calcul dans l'appli) ;
-- la vue reste pour compatibilité (export Excel, tableau de bord).
CREATE OR REPLACE VIEW v_relances_a_faire AS
SELECT
    'offre' AS entite_type, id, entreprise_nom AS nom, titre AS detail, zone, statut,
    date_candidature AS date_action, date_relance, url_directe AS url
FROM offres
WHERE statut IN ('Postulée', 'Relancée', 'En attente')
  AND date_candidature IS NOT NULL
  AND COALESCE(date_relance, date_candidature) <= CURRENT_DATE - INTERVAL '10 days'
UNION ALL
SELECT
    'entreprise' AS entite_type, id, nom, COALESCE(libelle_naf, '') AS detail, zone, statut,
    date_contact AS date_action, date_relance, COALESCE(url_carrieres, site_web, url_lba, '') AS url
FROM entreprises
WHERE statut IN ('Contactée', 'Relancée', 'En attente')
  AND date_contact IS NOT NULL
  AND COALESCE(date_relance, date_contact) <= CURRENT_DATE - INTERVAL '10 days'
ORDER BY date_action ASC;

-- Déploiement : les offres déjà notifiées ne doivent pas repartir en alerte « prioritaire ».
UPDATE offres SET alerte_prioritaire_at = notified_at
WHERE alerte_prioritaire_at IS NULL AND notified_at IS NOT NULL;
-- Capgemini (panne connue, corrigée le 13/12) : on attend la prochaine collecte pour annoncer « rétablie ».
INSERT INTO notif_state (cle, last_sent, data) VALUES ('source:capgemini_api', NOW(), '{"en_panne": true}')
ON CONFLICT (cle) DO NOTHING;

GRANT SELECT, INSERT, UPDATE, DELETE ON reglages, profil, lettres, notif_state, notif_queue TO carriere_app;
GRANT SELECT ON v_relances_a_faire TO carriere_app;
GRANT USAGE, SELECT ON SEQUENCE lettres_id_seq, notif_queue_id_seq TO carriere_app;
GRANT DELETE ON offres, collectes TO carriere_app;
GRANT EXECUTE ON FUNCTION f_unaccent(text) TO carriere_app;

COMMIT;
