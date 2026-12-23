package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"math"
	"net/http"
	"runtime/debug"
	"strconv"
	"strings"
	"sync/atomic"
	"time"
)

// Anime fallback: AniBridge's mappings. Only for anime, and only when MetaDB's own matching (TheTVDB orders, air
// dates) can't place an episode. AniBridge's open mappings (MIT, github.com/anibridge/anibridge-mappings) say which
// TMDB season and episode an AniDB, AniList, MyAnimeList, TheTVDB or TMDB episode of an anime is:
// "anidb:123:R" {"tmdb_show:1399:s2": {"1-12": "1-12"}}.
//
// animeApi (github.com/nattadasu/animeApi, AGPL-3.0, downloaded while running, not copied here) links anime sites'
// ids to each other and to TMDB's show or movie: the way in for Kitsu and SIMKL, which AniBridge doesn't cover.

type rangePair struct {
	src string
	tgt *string // nil: no TMDB counterpart
}

type target struct {
	name   string // "tmdb_show:1399:s2"
	ranges []rangePair
}

// Mappings: source descriptor -> its TMDB targets, in the file's order.
type Mappings map[string][]target

type animeRecord struct {
	tmdb                int
	kind                string
	anidb, anilist, mal int
}

var (
	mappings atomic.Pointer[Mappings]
	animeAPI atomic.Pointer[map[string]animeRecord]
	// Our key -> animeApi's, in the order they're tried.
	animeSites = [][2]string{{"anilist", "anilist"}, {"mal", "myanimelist"}, {"kitsu", "kitsu"}, {"simkl", "simkl"}}
)

func init() {
	mappings.Store(&Mappings{})
	animeAPI.Store(&map[string]animeRecord{})
}

var keptSources = map[string]bool{"anidb": true, "anilist": true, "mal": true, "tvdb_show": true, "tmdb_show": true}

// loadMappings reads AniBridge's file a piece at a time, keeping only sources numbered by AniDB, AniList,
// MyAnimeList, TheTVDB or TMDB, and their TMDB targets: the whole file is far bigger in memory.
func loadMappings(r io.Reader) (Mappings, error) {
	dec := json.NewDecoder(r)
	if err := expectDelim(dec, '{'); err != nil {
		return nil, err
	}
	out := Mappings{}
	for dec.More() {
		tok, err := dec.Token()
		if err != nil {
			return nil, err
		}
		source, _ := tok.(string)
		if !keptSources[strings.SplitN(source, ":", 2)[0]] {
			var skip json.RawMessage
			if err := dec.Decode(&skip); err != nil {
				return nil, err
			}
			continue
		}
		targets, err := readTargets(dec)
		if err != nil {
			return nil, fmt.Errorf("%s: %w", source, err)
		}
		if len(targets) > 0 {
			out[source] = targets
		}
	}
	return out, nil
}

// readTargets reads {target: {range: range | null}}, keeping TMDB targets in order.
func readTargets(dec *json.Decoder) ([]target, error) {
	if err := expectDelim(dec, '{'); err != nil {
		return nil, err
	}
	var out []target
	for dec.More() {
		tok, err := dec.Token()
		if err != nil {
			return nil, err
		}
		name, _ := tok.(string)
		if err := expectDelim(dec, '{'); err != nil {
			return nil, err
		}
		t := target{name: name}
		for dec.More() {
			k, err := dec.Token()
			if err != nil {
				return nil, err
			}
			var v *string
			if err := dec.Decode(&v); err != nil {
				return nil, err
			}
			src, _ := k.(string)
			t.ranges = append(t.ranges, rangePair{src, v})
		}
		if _, err := dec.Token(); err != nil { // }
			return nil, err
		}
		if strings.HasPrefix(name, "tmdb_show:") || strings.HasPrefix(name, "tmdb_movie:") {
			out = append(out, t)
		}
	}
	_, err := dec.Token() // }
	return out, err
}

func expectDelim(dec *json.Decoder, want json.Delim) error {
	tok, err := dec.Token()
	if err != nil {
		return err
	}
	if d, ok := tok.(json.Delim); !ok || d != want {
		return fmt.Errorf("expected %q, got %v", want, tok)
	}
	return nil
}

// loadAnimeAPI indexes animeApi's records (a list of them, or an object of them) by "site:id".
func loadAnimeAPI(data []byte) (map[string]animeRecord, error) {
	var list []json.RawMessage
	if t := bytes.TrimSpace(data); len(t) > 0 && t[0] == '{' {
		var obj map[string]json.RawMessage
		if err := json.Unmarshal(data, &obj); err != nil {
			return nil, err
		}
		for _, v := range obj {
			list = append(list, v)
		}
	} else if err := json.Unmarshal(data, &list); err != nil {
		return nil, err
	}
	whole := func(v any) int { // animeApi's ids are whole numbers; anything else (null, text) isn't an id
		f, ok := v.(float64)
		if !ok || f != math.Trunc(f) || f < 1 || f > 1e12 {
			return 0
		}
		return int(f)
	}
	index := map[string]animeRecord{}
	for _, raw := range list {
		var r map[string]any
		if json.Unmarshal(raw, &r) != nil || r == nil {
			continue
		}
		kind, _ := r["themoviedb_type"].(string)
		rec := animeRecord{tmdb: whole(r["themoviedb"]), kind: kind, anidb: whole(r["anidb"]), anilist: whole(r["anilist"]), mal: whole(r["myanimelist"])}
		for _, site := range animeSites {
			if id := whole(r[site[1]]); id != 0 {
				index[site[0]+":"+strconv.Itoa(id)] = rec
			}
		}
	}
	return index, nil
}

// refreshMappings fetches AniBridge's mappings and animeApi now and once a day. Until the first fetch that one isn't used.
func refreshMappings(mappingsURL, animeAPIURL string) {
	go keepFetched("AniBridge mappings", mappingsURL, func(r io.Reader) (int, error) {
		m, err := loadMappings(r)
		if err == nil {
			mappings.Store(&m)
		}
		return len(m), err
	})
	go keepFetched("animeApi", animeAPIURL, func(r io.Reader) (int, error) {
		data, err := io.ReadAll(r)
		if err != nil {
			return 0, err
		}
		idx, err := loadAnimeAPI(data)
		if err == nil {
			animeAPI.Store(&idx)
		}
		return len(idx), err
	})
}

var retryFetch = 10 * time.Minute // the network may only just be up: a day without them would leave anime unplaced

func keepFetched(what, url string, load func(io.Reader) (int, error)) {
	for url != "" {
		n, err := fetchInto(url, load)
		debug.FreeOSMemory() // the file is parsed and dropped: give the memory back
		if err != nil {
			log.Printf("%s: can't fetch them (%v); trying again in %v", what, err, retryFetch)
			time.Sleep(retryFetch)
			continue
		}
		log.Printf("%s: %d entries", what, n)
		time.Sleep(24 * time.Hour)
	}
}

func fetchInto(url string, load func(io.Reader) (int, error)) (int, error) {
	res, err := (&http.Client{Timeout: 5 * time.Minute}).Get(url)
	if err != nil {
		return 0, err
	}
	defer res.Body.Close()
	if res.StatusCode != 200 {
		return 0, fmt.Errorf("%s answered %d", url, res.StatusCode)
	}
	return load(res.Body)
}

// span: "5" -> (5, 5), "1-12" -> (1, 12), "13-" -> (13, open).
func span(r string) (lo, hi int, open, ok bool) {
	a, b, dash := strings.Cut(r, "-")
	lo, err := strconv.Atoi(a)
	if err != nil {
		return 0, 0, false, false
	}
	if !dash {
		return lo, lo, false, true
	}
	if b == "" {
		return lo, 0, true, true
	}
	hi, err = strconv.Atoi(b)
	return lo, hi, false, err == nil
}

// targetEpisode: the target episode for the source episode offset places into its range. Targets can skip
// ("1-6,8-13") and weigh ("|2": each source episode is two target episodes, so the second counts as watched; "|-2":
// two source episodes make one). 0 if past the end.
func targetEpisode(tgt string, offset int) int {
	spec, ratio, _ := strings.Cut(tgt, "|")
	n := 1
	if ratio != "" {
		var err error
		if n, err = strconv.Atoi(ratio); err != nil || n == 0 {
			return 0
		}
	}
	i := offset*n + n - 1
	if n < 0 {
		i = offset / -n
	}
	for _, part := range strings.Split(spec, ",") {
		lo, hi, open, ok := span(part)
		if !ok {
			return 0
		}
		if open || i < hi-lo+1 {
			return lo + i
		}
		i -= hi - lo + 1
	}
	return 0
}

// Mapped is where AniBridge's mappings place a play.
type Mapped struct {
	Skip            bool // they say it has no TMDB counterpart
	TmdbID          int
	Season, Episode int
}

// mapNumbering places a play numbered by the first descriptor the mappings know. nil if they know none.
func mapNumbering(media string, descs []string, episode int) *Mapped {
	m := *mappings.Load()
	want := "tmdb_show"
	if media == "movie" {
		want = "tmdb_movie"
	}
	for _, desc := range descs {
		for _, t := range m[desc] {
			parts := strings.Split(t.name, ":")
			if parts[0] != want || len(parts) < 2 {
				continue
			}
			tmdbID, err := strconv.Atoi(parts[1])
			if err != nil {
				continue
			}
			season := 0
			if len(parts) > 2 && strings.HasPrefix(parts[2], "s") {
				season, _ = strconv.Atoi(parts[2][1:])
			}
			for _, r := range t.ranges {
				lo, hi, open, ok := span(r.src)
				if !ok {
					continue
				}
				if media == "movie" || lo <= episode && (open || episode <= hi) {
					if r.tgt == nil {
						return &Mapped{Skip: true}
					}
					if media == "movie" {
						return &Mapped{TmdbID: tmdbID}
					}
					if e := targetEpisode(*r.tgt, episode-lo); e != 0 {
						return &Mapped{TmdbID: tmdbID, Season: season, Episode: e}
					}
				}
			}
		}
	}
	return nil
}

// descriptors: the show's numbering as AniBridge describes it, from the ids the media server has and how it numbers.
func descriptors(media string, ids map[string]string, season int, numbering string) []string {
	has := func(k string) bool { _, err := strconv.Atoi(ids[k]); return err == nil }
	if media == "movie" {
		if has("anidb") {
			return []string{"anidb:" + ids["anidb"] + ":R"}
		}
		return nil
	}
	var out []string
	switch numbering {
	case "anidb": // numbered per entry, every season from 1: AniDB's, AniList's or MyAnimeList's entry
		if has("anidb") {
			scope := "R"
			if season == 0 {
				scope = "S"
			}
			out = append(out, "anidb:"+ids["anidb"]+":"+scope)
		}
		if season != 0 {
			for _, site := range []string{"anilist", "mal"} {
				if has(site) {
					out = append(out, site+":"+ids[site])
				}
			}
		}
		return out
	case "tmdb":
		if has("tmdb") {
			out = append(out, fmt.Sprintf("tmdb_show:%s:s%d", ids["tmdb"], season))
		}
	case "tvdb-default":
		if has("tvdb") {
			out = append(out, fmt.Sprintf("tvdb_show:%s:s%d", ids["tvdb"], season))
		}
	case "":
		if has("tvdb") {
			out = append(out, fmt.Sprintf("tvdb_show:%s:s%d", ids["tvdb"], season))
		}
		if has("tmdb") {
			out = append(out, fmt.Sprintf("tmdb_show:%s:s%d", ids["tmdb"], season))
		}
	}
	return out
}

// fromAnimeSites: the TMDB id (0 if neither AniBridge nor animeApi knows it) of a title known by AniList,
// MyAnimeList, Kitsu or SIMKL ids, and the ids with any AniDB, AniList and MyAnimeList ids animeApi adds.
func fromAnimeSites(media string, ids map[string]string) (int, map[string]string) {
	out := map[string]string{}
	for k, v := range ids {
		out[k] = v
	}
	want := "tmdb_show:"
	if media == "movie" {
		want = "tmdb_movie:"
	}
	found := 0
	m := *mappings.Load()
	for _, site := range []string{"anilist", "mal"} { // AniBridge's mappings first: it checks them by hand
		if _, err := strconv.Atoi(ids[site]); err != nil {
			continue
		}
		for _, t := range m[site+":"+ids[site]] {
			if strings.HasPrefix(t.name, want) {
				found, _ = strconv.Atoi(strings.Split(t.name, ":")[1])
				break
			}
		}
		if found != 0 {
			break
		}
	}
	index := *animeAPI.Load()
	for _, site := range animeSites {
		r, ok := index[site[0]+":"+ids[site[0]]]
		if !ok {
			continue
		}
		for k, v := range map[string]int{"anidb": r.anidb, "anilist": r.anilist, "mal": r.mal} {
			if _, have := out[k]; !have && v != 0 {
				out[k] = strconv.Itoa(v)
			}
		}
		if found == 0 && r.tmdb != 0 && r.kind == media {
			found = r.tmdb
		}
	}
	return found, out
}
