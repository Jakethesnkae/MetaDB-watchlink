package main

import (
	"crypto/sha256"
	"database/sql"
	"encoding/base64"
	"regexp"
	"strconv"
	"time"
)

// Who is calling, and saving plays, in MetaDB's own tables (web/db/auth.sql and migrations 0002 and 0013).

const maxStep = 2000 // episodes logged by one play, as on the site

// keyHash is how MetaDB stores API keys: base64url SHA-256, no padding.
func keyHash(key string) string {
	sum := sha256.Sum256([]byte(key))
	return base64.RawURLEncoding.EncodeToString(sum[:])
}

// userFor: the key owner's user id, with the same rules as MetaDB's API: unknown, off or expired keys and suspended
// accounts are refused.
func userFor(db *sql.DB, key string) (string, error) {
	var userID string
	var usable, suspended bool
	err := db.QueryRow(`SELECT k."referenceId",
		       coalesce(k.enabled, true) AND (k."expiresAt" IS NULL OR k."expiresAt" > now()),
		       coalesce(u.banned, false) AND (u."banExpires" IS NULL OR u."banExpires" > now())
		FROM apikey k JOIN "user" u ON u.id = k."referenceId" WHERE k.key = $1`, keyHash(key)).Scan(&userID, &usable, &suspended)
	if err == sql.ErrNoRows || err == nil && !usable {
		return "", &Fail{401, "invalid_api_key", "That API key is invalid, revoked or expired.", ""}
	}
	if err != nil {
		return "", err
	}
	if suspended {
		return "", &Fail{403, "account_suspended", "The account that owns this API key is suspended.", ""}
	}
	_, err = db.Exec(`UPDATE apikey SET "lastRequest" = now() WHERE key = $1`, keyHash(key)) // "last used" on Settings
	return userID, err
}

var metadbID = regexp.MustCompile(`^[mt]\d+$`)

// markWatched logs a play. Progress only moves forward, so a rewatch or a play sent twice changes nothing; reaching
// the last episode completes the show. New log rows get at, so imported history lands on the day it was watched.
// Returns the progress after the play, or nil if it isn't counted.
func markWatched(db *sql.DB, userID, media string, t *Title, season, episode int, at time.Time, span int) (*int, error) {
	entity, err := entityOf(t)
	if err != nil {
		return nil, err
	}
	if media == "tv" && t.TmdbID == 0 {
		return nil, &Fail{422, "no_episode_list", "This show has no TMDB record, so its episodes can't be counted.", ""}
	}
	n, total, minutes := facts(media, t, season, episode, span)
	if n == 0 {
		return nil, nil // a special, or an episode TMDB doesn't list
	}
	tx, err := db.Begin()
	if err != nil {
		return nil, err
	}
	defer tx.Rollback()
	was := 0
	err = tx.QueryRow("SELECT progress FROM library_entry WHERE user_id = $1 AND entity_id = $2 FOR UPDATE", userID, entity).Scan(&was)
	if err != nil && err != sql.ErrNoRows {
		return nil, err
	}
	to := min(n, was+maxStep)
	if to <= was {
		return &was, nil // already counted
	}
	status := "watching"
	if total > 0 && to >= total {
		status = "completed"
	}
	if err := snapshot(tx, t, entity); err != nil {
		return nil, err
	}
	if _, err := tx.Exec(`INSERT INTO library_entry (user_id, entity_id, status, progress) VALUES ($1, $2, $3, $4)
		ON CONFLICT (user_id, entity_id) DO UPDATE SET status = EXCLUDED.status, progress = EXCLUDED.progress, updated_at = now()`,
		userID, entity, status, to); err != nil {
		return nil, err
	}
	if _, err := tx.Exec(`INSERT INTO watch_event (user_id, entity_id, episode, minutes, watched_at)
		SELECT $1::text, $2::bigint, CASE WHEN $3::boolean THEN NULL ELSE n END, $4::int, $5::timestamptz
		FROM generate_series($6::int + 1, $7::int) n`,
		userID, entity, media == "movie", minutes, at, was, to); err != nil {
		return nil, err
	}
	// Watching or watched: it's no longer just "want to watch".
	if _, err := tx.Exec("DELETE FROM watchlist WHERE user_id = $1 AND entity_id = $2", userID, entity); err != nil {
		return nil, err
	}
	return &to, tx.Commit()
}

type execer interface {
	Exec(query string, args ...any) (sql.Result, error)
}

// snapshot fills in what lists and profiles show of a title (MetaDB does the same when someone rates or lists one).
func snapshot(db execer, t *Title, entity int64) error {
	var date any
	if d := t.Date(); d != "" {
		date = d
	}
	_, err := db.Exec("UPDATE entity SET name = $1, image_path = $2, release_date = $3, updated_at = now() WHERE id = $4",
		t.DisplayName(), nonEmpty(t.PosterPath), date, entity)
	return err
}

func entityOf(t *Title) (int64, error) {
	if !metadbID.MatchString(t.ID) {
		return 0, &Fail{502, "metadb_unavailable", "MetaDB's API returned no id for that title.", ""}
	}
	return strconv.ParseInt(t.ID[1:], 10, 64)
}

// rate saves a rating unless MetaDB has one made later (on the site, or by another source): the newer one wins.
func rate(db *sql.DB, userID string, t *Title, score float64, at time.Time) (bool, error) {
	entity, err := entityOf(t)
	if err != nil {
		return false, err
	}
	if err := snapshot(db, t, entity); err != nil {
		return false, err
	}
	res, err := db.Exec(`INSERT INTO rating (user_id, entity_id, score, rated_at) VALUES ($1, $2, $3, $4)
		ON CONFLICT (user_id, entity_id) DO UPDATE SET score = EXCLUDED.score, rated_at = EXCLUDED.rated_at
		WHERE rating.rated_at < EXCLUDED.rated_at AND rating.score <> EXCLUDED.score`, userID, entity, score, at)
	if err != nil {
		return false, err
	}
	n, err := res.RowsAffected()
	return n == 1, err
}

// addToWatchlist adds a title to the watchlist, as MetaDB's own Trakt import does: not once it's being watched or
// was watched (tracked), since watching takes it off the watchlist.
func addToWatchlist(db *sql.DB, userID string, t *Title, at time.Time) (bool, error) {
	entity, err := entityOf(t)
	if err != nil {
		return false, err
	}
	if err := snapshot(db, t, entity); err != nil {
		return false, err
	}
	res, err := db.Exec(`INSERT INTO watchlist (user_id, entity_id, added_at)
		SELECT $1::text, $2::bigint, $3::timestamptz WHERE NOT EXISTS (SELECT 1 FROM library_entry WHERE user_id = $1 AND entity_id = $2)
		ON CONFLICT DO NOTHING`, userID, entity, at)
	if err != nil {
		return false, err
	}
	n, err := res.RowsAffected()
	return n == 1, err
}

func nonEmpty(s *string) any {
	if s == nil || *s == "" {
		return nil
	}
	return *s
}
