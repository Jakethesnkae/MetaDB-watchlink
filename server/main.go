// MetaDB Watchlink's matcher: finds the MetaDB title and TMDB episode for each play a Watchlink bot reads, and saves
// it on MetaDB through MetaDB's public API with the bot's API key (PUT /me/watched, /rating, /me/watchlist).
//
// It runs inside the bot's container, on 127.0.0.1 (bot.py starts it). Nothing runs on MetaDB's side.
//
//	POST /api/watched/{movie|tv}/{id}   Authorization: Bearer <MetaDB API key>
//	     {"season": 2, "episode": 5, "watched_at": "2026-12-10T21:30:00Z",   (all optional for a movie)
//	      "aired": "2012-04-15", "episode_title": "The Night Lands",          (to find the TMDB episode)
//	      "span": 0, "name": "Game of Thrones", "year": 2011,                 (more episodes in the file; to find the title)
//	      "numbering": "tvdb-default",                                         (how the server numbers: see tmdbEpisode)
//	      "ids": {"tmdb": 1399, "tvdb": 121361},                               (the show's ids, for the anime fallback)
//	      "look": true}                                                        (only say how it's matched, and save nothing)
//	{id} can be "search": the title is then found by anime sites' ids, else by name and year (see identify).
//	POST /api/rating/{movie|tv}/{id}    {"score": 8.5, "rated_at": "…", "name", "year", "ids"}   (0.5 to 10; the newer rating wins)
//	POST /api/watchlist/{movie|tv}/{id} {"added_at": "…", "name", "year", "ids"}   (skipped once you track the title)
//	GET  /api/me                        Authorization: Bearer <MetaDB API key>   (MetaDB's /api/v1/me: 200 if the key works)
//	GET  /health
package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"math"
	"net/http"
	"os"
	"regexp"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"
)

var metadbAPI = strings.TrimRight(env("METADB_API_URL", "https://metadb.net"), "/")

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

type server struct{}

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
	log.Printf("error: %v", err)
	answer(w, 500, map[string]any{"error": map[string]string{"code": "internal", "message": "Something went wrong: " + err.Error()}})
}

func (s *server) health(w http.ResponseWriter, r *http.Request) {
	answer(w, 200, map[string]any{"status": "ok", "anibridge_mappings": len(*mappings.Load()), "animeapi": len(*animeAPI.Load())})
}

// me lets a bot's setup check its API key.
func (s *server) me(w http.ResponseWriter, r *http.Request) {
	m := bearer.FindStringSubmatch(r.Header.Get("Authorization"))
	if m == nil {
		fail(w, &Fail{401, "unauthorized", "Send your MetaDB API key: `Authorization: Bearer <key>`.", ""})
		return
	}
	var me struct {
		Username string `json:"username"`
	}
	if err := apiGet("/api/v1/me", m[1], &me); err != nil {
		fail(w, err)
		return
	}
	answer(w, 200, map[string]any{"ok": true, "username": me.Username})
}

// play is a request body, checked.
type play struct {
	season, episode, year, span int
	at                          time.Time
	aired, epTitle, name        string
	numbering                   string
	ids                         map[string]string
	score                       float64 // a rating
	look                        bool    // only say how it's matched: nothing is saved
	titleBy                     string  // how the title was found (see titleBy)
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
	if raw, set := body["look"]; set && json.Unmarshal(raw, &p.look) != nil {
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
	var result map[string]any
	if action == "watched" {
		result, err = s.place(media, ref, key, p)
	} else {
		result, err = s.keep(action, media, ref, key, p)
	}
	if err != nil {
		fail(w, err)
		return
	}
	answer(w, 200, result)
}

// keep saves a rating or a watchlist entry. "saved" is false when MetaDB keeps what it has: a rating made there
// later, or a title already tracked or on the watchlist.
func (s *server) keep(action, media, ref, key string, p *play) (map[string]any, error) {
	t, err := findTitle(media, ref, key, p)
	if err != nil {
		return nil, err
	}
	var saved bool
	if action == "rating" {
		saved, err = rate(key, media, t, p.score, p.at)
	} else {
		saved, err = addToWatchlist(key, media, t)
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
	p.titleBy = titleBy(ref)
	if ref == "search" { // no TMDB, IMDb, TheTVDB or AniDB id: anime sites' ids, else the title
		tmdbID, ids := fromAnimeSites(media, p.ids)
		p.ids = ids
		if tmdbID != 0 {
			ref, p.titleBy = strconv.Itoa(tmdbID), "anime-sites"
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
		p.titleBy = "anime-sites"
		t, err = title(media, strconv.Itoa(hit.TmdbID), key)
	}
	return t, err
}

// titleBy: what a title was found by: "tmdb", "imdb", "tvdb", "anidb" or "metadb" (that id), "name" (searched by name and
// year) or "anime-sites" (AniBridge's mappings or animeApi).
func titleBy(ref string) string {
	if ref == "search" {
		return "name"
	}
	if site, _, ok := strings.Cut(ref, "-"); ok {
		return site
	}
	if strings.HasPrefix(ref, "t") || strings.HasPrefix(ref, "m") {
		return "metadb"
	}
	return "tmdb"
}

// place finds the title and TMDB episode for a play and logs it.
func (s *server) place(media, ref, key string, p *play) (map[string]any, error) {
	t, err := findTitle(media, ref, key, p)
	if err != nil {
		return nil, err
	}
	season, episode, unplaced := p.season, p.episode, ""
	uncountable := false // MetaDB has no episode to log it as, so matching it by hand can't help either
	episodeBy := ""      // "tvdb-order", "date", "title", "anibridge", or "number" (kept as the server numbers it)
	if media == "tv" {
		episodeBy = "number"
	}
	if media == "tv" && t.TmdbID != 0 {
		ps, pe, by, err := tmdbEpisode(t, key, season, episode, p.aired, p.epTitle, p.numbering)
		tvdbDown := err == errTvdbDown
		if err != nil && !tvdbDown {
			return nil, err
		}
		if by == "" && isAnime(t) { // MetaDB's own matching couldn't: AniBridge, for anime only
			if hit := mapNumbering("tv", descriptors("tv", p.ids, season, p.numbering), episode); hit != nil && hit.Skip {
				unplaced, uncountable = "AniBridge's mappings say it has no TMDB counterpart", true
			} else if hit != nil {
				if hit.TmdbID != t.TmdbID {
					if t, err = title("tv", strconv.Itoa(hit.TmdbID), key); err != nil {
						return nil, err
					}
				}
				ps, pe, by = hit.Season, hit.Episode, "anibridge"
			}
		}
		if by != "" {
			season, episode, episodeBy = ps, pe, by
		} else if tvdbDown && unplaced == "" {
			unplaced = "TheTVDB isn't answering MetaDB right now, so its episode can't be told; it's tried again by itself"
		} else if p.numbering == "anidb" && unplaced == "" {
			unplaced = "it's numbered by AniDB (every season from 1) and nothing placed it on TMDB: no air date, no mapping"
		} else if unplaced == "" {
			extra, err := onlyOnTvdb(t, key, season, episode, p.numbering)
			if err != nil {
				return nil, err
			}
			if extra {
				unplaced, uncountable = "TheTVDB has this episode but TMDB doesn't, and MetaDB counts TMDB's episodes", true
			}
		}
	}
	out := about(t)
	out["id"] = t.ID
	matched := map[string]any{"title_by": p.titleBy, "tmdb": t.TmdbID, "imdb": t.ExternalIDs.Imdb, "tvdb": t.ExternalIDs.Tvdb}
	out["matched"] = matched
	if unplaced != "" {
		out["progress"], out["note"], out["uncountable"] = nil, unplaced, uncountable
		return out, nil
	}
	if media == "tv" {
		matched["episode_by"], matched["season"], matched["episode"] = episodeBy, season, episode
	}
	n, _, _ := facts(media, t, season, episode, p.span)
	if media == "tv" && n > 0 && t.TmdbID != 0 {
		date, yes, err := unaired(t, key, n, time.Now())
		if err != nil {
			return nil, err
		}
		if yes {
			if date == "" {
				date = "no date yet"
			}
			out["progress"], out["unaired"], out["note"] = nil, true, "it hasn't aired yet on TMDB ("+date+"); it's sent once it has"
			return out, nil
		}
	}
	var progress *int
	if !p.look {
		if progress, err = markWatched(key, media, t, season, episode, p.at, p.span); err != nil {
			return nil, err
		}
	} else if n > 0 {
		progress = &n
	}
	out["progress"] = progress
	if progress == nil {
		out["note"] = "TMDB doesn't list that episode (yet), so it isn't counted"
		if season == 0 {
			out["note"], out["uncountable"] = "it's a special on TMDB, and MetaDB doesn't count specials", true
		}
	}
	return out, nil
}

// logged writes the request line and status: never headers, which hold API keys.
func logged(h http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		rec := &status{ResponseWriter: w, code: 200}
		h.ServeHTTP(rec, r)
		if r.URL.Path != "/health" { // the bot checks it while starting: not worth a line each time
			log.Printf("%s %q %d", r.Method, r.URL.Path, rec.code) // %q: a line break in it can't fake a line of the log
		}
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

func main() {
	if os.Getenv("STOP_WITH_PARENT") != "" { // started by bot.py: its end, however it ends, closes our stdin
		go func() {
			io.Copy(io.Discard, os.Stdin)
			os.Exit(0)
		}()
	}
	listen := env("LISTEN", "127.0.0.1:"+env("PORT", "8090"))
	log.Printf("MetaDB Watchlink matcher on %s, MetaDB API at %s", listen, metadbAPI)
	refreshMappings(env("MAPPINGS_URL", "https://github.com/anibridge/anibridge-mappings/releases/download/v3/mappings.min.json"),
		env("ANIMEAPI_URL", "https://animeapi.my.id/animeApi.json"))
	s := &server{}
	mux := http.NewServeMux()
	mux.HandleFunc("GET /health", s.health)
	mux.HandleFunc("GET /api/me", s.me)
	for _, a := range []string{"watched", "rating", "watchlist"} {
		mux.HandleFunc("/api/"+a+"/", s.act)
	}
	mux.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
		fail(w, &Fail{404, "not_found", "No such endpoint.", ""})
	})
	srv := &http.Server{Addr: listen, Handler: logged(mux), ReadHeaderTimeout: 10 * time.Second}
	log.Fatal(srv.ListenAndServe())
}
