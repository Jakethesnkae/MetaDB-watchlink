// MetaDB Watchlink server: saves plays sent by Watchlink bots into a MetaDB account.
//
// Runs on the MetaDB server, next to MetaDB's containers, and changes nothing in MetaDB's code. It checks the MetaDB
// API key the bot sends against MetaDB's own apikey table, reads the title through MetaDB's public API, and logs the
// play in MetaDB's watch tracking tables (library_entry, watch_event) the way the site's "episodes watched" does.
//
//	POST /api/watched/{movie|tv}/{id}   Authorization: Bearer <MetaDB API key>
//	     {"season": 2, "episode": 5, "watched_at": "2026-12-10T21:30:00Z",   (all optional for a movie)
//	      "aired": "2012-04-15", "episode_title": "The Night Lands",          (to find the TMDB episode)
//	      "span": 0, "name": "Game of Thrones", "year": 2011,                 (more episodes in the file; to find the title)
//	      "numbering": "tvdb-default",                                         (how the server numbers: see tmdbEpisode)
//	      "ids": {"tmdb": 1399, "tvdb": 121361}}                               (the show's ids, for the anime fallback)
//	{id} can be "search": the title is then found by anime sites' ids, else by name and year (see identify).
//	POST /api/rating/{movie|tv}/{id}    {"score": 8.5, "rated_at": "…", "name", "year", "ids"}   (0.5 to 10; the newer rating wins)
//	POST /api/watchlist/{movie|tv}/{id} {"added_at": "…", "name", "year", "ids"}   (skipped once you track the title)
//	GET  /api/me                        Authorization: Bearer <MetaDB API key>   (200 if the key works)
//	GET  /health
package main

import (
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"math"
	"net/http"
	"net/url"
	"os"
	"regexp"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	_ "github.com/lib/pq"
)

var metadbAPI = strings.TrimRight(env("METADB_API_URL", "http://api:8080"), "/")

func env(k, def string) string {
	if v, ok := os.LookupEnv(k); ok {
		return v
	}
	return def
}

var (
	actionPath = regexp.MustCompile(`^/api/(watched|rating|watchlist)/(movie|tv)/([^/?]+)$`)
	idRe       = regexp.MustCompile(`^([mt]\d{1,15}|\d{1,9}|(tvdb|anidb)-\d{1,9}|imdb-tt\d{1,10}|search)$`) // MetaDB's API's ids, or search
	bearer     = regexp.MustCompile(`(?i)^Bearer\s+(\S+)\s*$`)
	dateRe     = regexp.MustCompile(`^\d{4}-\d{2}-\d{2}$`)
	idValue    = regexp.MustCompile(`^\d{1,9}$`)
	idKeys     = map[string]bool{"tmdb": true, "tvdb": true, "anidb": true, "anilist": true, "mal": true, "kitsu": true, "simkl": true}
)

type server struct{ db *sql.DB }

func answer(w http.ResponseWriter, status int, body any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	enc := json.NewEncoder(w)
	enc.SetEscapeHTML(false) // "<key>" in messages, as written
	enc.Encode(body)
}

func fail(w http.ResponseWriter, err error) {
	var f *Fail
	if errors.As(err, &f) {
		if f.RetryAfter != "" {
			w.Header().Set("Retry-After", f.RetryAfter)
		}
		answer(w, f.Status, map[string]any{"error": map[string]string{"code": f.Code, "message": f.Message}})
		return
	}
	log.Printf("database error: %v", err)
	answer(w, 503, map[string]any{"error": map[string]string{"code": "db_unavailable", "message": "MetaDB's database had a problem. Try again."}})
}

func (s *server) health(w http.ResponseWriter, r *http.Request) {
	var one int
	if err := s.db.QueryRow("SELECT 1 FROM watch_event LIMIT 1").Scan(&one); err != nil && err != sql.ErrNoRows { // also confirms the tracking tables exist
		answer(w, 503, map[string]any{"error": map[string]string{"code": "db_unavailable", "message": "MetaDB's database can't be reached."}})
		return
	}
	answer(w, 200, map[string]any{"status": "ok", "anibridge_mappings": len(*mappings.Load()), "animeapi": len(*animeAPI.Load())})
}

// me lets a bot's setup check its API key.
func (s *server) me(w http.ResponseWriter, r *http.Request) {
	m := bearer.FindStringSubmatch(r.Header.Get("Authorization"))
	if m == nil {
		fail(w, &Fail{401, "unauthorized", "Send your MetaDB API key: `Authorization: Bearer <key>`.", ""})
		return
	}
	if _, err := userFor(s.db, m[1]); err != nil {
		var f *Fail
		if !errors.As(err, &f) {
			err = &Fail{503, "db_unavailable", "MetaDB's database can't be reached.", ""}
		}
		fail(w, err)
		return
	}
	answer(w, 200, map[string]bool{"ok": true})
}

// play is a request body, checked.
type play struct {
	season, episode, year, span int
	at                          time.Time
	aired, epTitle, name        string
	numbering                   string
	ids                         map[string]string
	score                       float64 // a rating
}

// when names each action's date in the request body.
var when = map[string]string{"watched": "watched_at", "rating": "rated_at", "watchlist": "added_at"}

func invalid(msg string) error { return &Fail{400, "invalid_request", msg, ""} }

func readPlay(action, media string, body map[string]json.RawMessage) (*play, error) {
	p := &play{at: time.Now().UTC(), ids: map[string]string{}}
	var problems []string
	whole := func(key string, lo, hi int) int {
		var f float64
		if json.Unmarshal(body[key], &f) != nil || f < float64(lo) || f > float64(hi) || f != math.Trunc(f) {
			problems = append(problems, fmt.Sprintf("%s: expected a whole number from %d to %d", key, lo, hi))
			return 0
		}
		return int(f)
	}
	if media == "tv" && action == "watched" {
		p.season, p.episode = whole("season", 0, 9999), whole("episode", 1, 99999)
	}
	if action == "rating" {
		if json.Unmarshal(body["score"], &p.score) != nil || p.score < 0.5 || p.score > 10 || p.score*2 != math.Trunc(p.score*2) {
			problems = append(problems, "score: 0.5 to 10, in steps of 0.5")
		}
	}
	at := when[action]
	if raw, ok := body[at]; ok && string(raw) != "null" {
		var s string
		t, err := time.Time{}, json.Unmarshal(raw, &s)
		if err == nil {
			t, err = time.Parse(time.RFC3339Nano, s)
		}
		switch {
		case err != nil:
			problems = append(problems, at+": use ISO 8601 with a time zone, e.g. 2026-12-10T21:30:00Z")
		case t.Year() < 1900:
			problems = append(problems, at+": expected a date from 1900 on")
		case t.Before(p.at):
			p.at = t // a server clock running fast counts as now
		}
	}
	if len(problems) > 0 {
		return nil, invalid(strings.Join(problems, "; "))
	}

	ok := true
	text := func(key string, max int) string {
		raw, set := body[key]
		if !set || string(raw) == "null" {
			return ""
		}
		var s string
		if json.Unmarshal(raw, &s) != nil || utf8.RuneCountInString(s) > max {
			ok = false
		}
		return s
	}
	number := func(key string, lo, hi int) int {
		raw, set := body[key]
		if !set || string(raw) == "null" {
			return 0
		}
		var f float64
		if json.Unmarshal(raw, &f) != nil || f < float64(lo) || f > float64(hi) || f != math.Trunc(f) {
			ok = false
		}
		return int(f)
	}
	p.aired, p.epTitle, p.name = text("aired", 10), text("episode_title", 500), text("name", 500)
	if p.aired != "" {
		if _, err := time.Parse("2006-01-02", p.aired); err != nil || !dateRe.MatchString(p.aired) {
			ok = false
		}
	}
	p.year, p.span = number("year", 1870, 2100), number("span", 0, 50)
	if p.numbering = text("numbering", 20); p.numbering != "" && !numberings[p.numbering] {
		ok = false
	}
	if raw, set := body["ids"]; set && string(raw) != "null" {
		var ids map[string]json.RawMessage
		if json.Unmarshal(raw, &ids) != nil {
			ok = false
		}
		for k, v := range ids {
			var s string
			if json.Unmarshal(v, &s) != nil { // a number is fine too
				s = string(v)
			}
			if !idKeys[k] || !idValue.MatchString(s) {
				ok = false
			}
			p.ids[k] = s
		}
	}
	if !ok {
		return nil, invalid("aired: a date like 2012-04-15; episode_title, name: text; year: like 2011; span: 0 to 50; " +
			"numbering: tmdb, tvdb-default, tvdb-dvd, tvdb-absolute, anidb; ids: {tmdb, tvdb, anidb, anilist, mal, kitsu, simkl: digits}")
	}
	return p, nil
}

func (s *server) act(w http.ResponseWriter, r *http.Request) {
	m := actionPath.FindStringSubmatch(r.URL.Path)
	if m == nil || r.Method != "POST" {
		fail(w, &Fail{404, "not_found", "No such endpoint.", ""})
		return
	}
	action, media, ref := m[1], m[2], m[3]
	if !idRe.MatchString(ref) {
		fail(w, invalid("id: use a MetaDB id (m1042, t87), a TMDB id, or imdb-tt…, tvdb-…, anidb-…"))
		return
	}
	auth := bearer.FindStringSubmatch(r.Header.Get("Authorization"))
	if auth == nil {
		fail(w, &Fail{401, "unauthorized", "Send your MetaDB API key: `Authorization: Bearer <key>`.", ""})
		return
	}
	key := auth[1]
	raw, err := io.ReadAll(io.LimitReader(r.Body, 65537))
	if err != nil || len(raw) > 65536 {
		fail(w, invalid("Request body too large."))
		return
	}
	body := map[string]json.RawMessage{}
	if len(strings.TrimSpace(string(raw))) > 0 {
		var any_ any
		if json.Unmarshal(raw, &any_) != nil {
			fail(w, invalid("Malformed JSON in request body."))
			return
		}
		if json.Unmarshal(raw, &body) != nil {
			fail(w, invalid("Expected a JSON object."))
			return
		}
	}
	p, err := readPlay(action, media, body)
	if err != nil {
		fail(w, err)
		return
	}
	userID, err := userFor(s.db, key)
	if err != nil {
		fail(w, err)
		return
	}
	var result map[string]any
	if action == "watched" {
		result, err = s.place(media, ref, key, userID, p)
	} else {
		result, err = s.keep(action, media, ref, key, userID, p)
	}
	if err != nil {
		fail(w, err)
		return
	}
	answer(w, 200, result)
}

// keep saves a rating or a watchlist entry. "saved" is false when MetaDB keeps what it has: a rating made there
// later, or a title already tracked or on the watchlist.
func (s *server) keep(action, media, ref, key, userID string, p *play) (map[string]any, error) {
	t, err := findTitle(media, ref, key, p)
	if err != nil {
		return nil, err
	}
	var saved bool
	if action == "rating" {
		saved, err = rate(s.db, userID, t, p.score, p.at)
	} else {
		saved, err = addToWatchlist(s.db, userID, t, p.at)
	}
	if err != nil {
		return nil, err
	}
	out := about(t)
	out["id"], out["saved"] = t.ID, saved
	return out, nil
}

// findTitle: the title a request names, by MetaDB's ids, else anime sites' ids, else name and year.
func findTitle(media, ref, key string, p *play) (*Title, error) {
	if ref == "search" { // no TMDB, IMDb, TheTVDB or AniDB id: anime sites' ids, else the title
		tmdbID, ids := fromAnimeSites(media, p.ids)
		p.ids = ids
		if tmdbID != 0 {
			ref = strconv.Itoa(tmdbID)
		} else if found, err := identify(media, p.name, p.year, p.aired, key); err != nil {
			return nil, err
		} else {
			ref = found
		}
	}
	t, err := title(media, ref, key)
	var f *Fail
	if errors.As(err, &f) && f.Status == 404 { // an anime MetaDB doesn't link to that AniDB id: AniBridge may know its TMDB id
		hit := mapNumbering(media, descriptors(media, p.ids, 1, "anidb"), 1)
		if hit == nil || hit.Skip {
			return nil, err
		}
		t, err = title(media, strconv.Itoa(hit.TmdbID), key)
	}
	return t, err
}

// place finds the title and TMDB episode for a play and logs it.
func (s *server) place(media, ref, key, userID string, p *play) (map[string]any, error) {
	t, err := findTitle(media, ref, key, p)
	if err != nil {
		return nil, err
	}
	season, episode, unplaced := p.season, p.episode, ""
	if media == "tv" && t.TmdbID != 0 {
		ps, pe, placed, err := tmdbEpisode(t, key, season, episode, p.aired, p.epTitle, p.numbering)
		if err != nil {
			return nil, err
		}
		if !placed && isAnime(t) { // MetaDB's own matching couldn't: AniBridge, for anime only
			if hit := mapNumbering("tv", descriptors("tv", p.ids, season, p.numbering), episode); hit != nil && hit.Skip {
				unplaced = "AniBridge's mappings say it has no TMDB counterpart"
			} else if hit != nil {
				if hit.TmdbID != t.TmdbID {
					if t, err = title("tv", strconv.Itoa(hit.TmdbID), key); err != nil {
						return nil, err
					}
				}
				ps, pe, placed = hit.Season, hit.Episode, true
			}
		}
		if placed {
			season, episode = ps, pe
		} else if p.numbering == "anidb" && unplaced == "" {
			unplaced = "it's numbered by AniDB (every season from 1) and nothing placed it on TMDB: no air date, no mapping"
		}
	}
	out := about(t)
	out["id"] = t.ID
	if unplaced != "" {
		out["progress"], out["note"] = nil, unplaced
		return out, nil
	}
	progress, err := markWatched(s.db, userID, media, t, season, episode, p.at, p.span)
	if err != nil {
		return nil, err
	}
	out["progress"] = progress
	if progress == nil {
		out["note"] = "TMDB doesn't list that episode (yet), so it isn't counted"
		if season == 0 {
			out["note"] = "specials aren't counted on MetaDB"
		}
	}
	return out, nil
}

// logged writes the request line and status: never headers, which hold API keys.
func logged(h http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		rec := &status{ResponseWriter: w, code: 200}
		h.ServeHTTP(rec, r)
		log.Printf("%s %s %d", r.Method, r.URL.Path, rec.code)
	})
}

type status struct {
	http.ResponseWriter
	code int
}

func (s *status) WriteHeader(code int) {
	s.code = code
	s.ResponseWriter.WriteHeader(code)
}

// dsn adds sslmode=disable when the address doesn't say: MetaDB's database runs on its Docker network without TLS.
func dsn(addr string) string {
	u, err := url.Parse(addr)
	if err != nil || u.Scheme == "" || u.Query().Has("sslmode") {
		return addr
	}
	q := u.Query()
	q.Set("sslmode", "disable")
	u.RawQuery = q.Encode()
	return u.String()
}

func main() {
	addr := os.Getenv("DATABASE_URL")
	if addr == "" {
		log.Fatal("Set DATABASE_URL to MetaDB's database (the same one MetaDB's api container uses).")
	}
	db, err := sql.Open("postgres", dsn(addr))
	if err != nil {
		log.Fatal(err)
	}
	db.SetMaxOpenConns(10)
	port := env("PORT", "8090")
	log.Printf("MetaDB Watchlink server on port %s, MetaDB API at %s", port, metadbAPI)
	go refreshMappings(env("MAPPINGS_URL", "https://github.com/anibridge/anibridge-mappings/releases/download/v3/mappings.min.json"),
		env("ANIMEAPI_URL", "https://animeapi.my.id/animeApi.json"))
	s := &server{db}
	mux := http.NewServeMux()
	mux.HandleFunc("GET /health", s.health)
	mux.HandleFunc("GET /api/me", s.me)
	for _, a := range []string{"watched", "rating", "watchlist"} {
		mux.HandleFunc("/api/"+a+"/", s.act)
	}
	mux.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
		fail(w, &Fail{404, "not_found", "No such endpoint.", ""})
	})
	srv := &http.Server{Addr: ":" + port, Handler: logged(mux), ReadHeaderTimeout: 10 * time.Second}
	log.Fatal(srv.ListenAndServe())
}
