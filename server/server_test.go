package main

import (
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"reflect"
	"strconv"
	"strings"
	"testing"
	"time"
)

func eq(t *testing.T, got, want any, why string) {
	t.Helper()
	if !reflect.DeepEqual(got, want) {
		t.Errorf("%s: got %v, want %v", why, got, want)
	}
}

func ip(i int) *int { return &i }

func got() *Title { // Game of Thrones, as far as it matters here
	t := &Title{TmdbID: 1399, NumberOfEpisodes: 20, EpisodeRunTime: []int{57}}
	for _, s := range [][2]int{{0, 5}, {1, 10}, {2, 10}} {
		t.Seasons = append(t.Seasons, struct {
			SeasonNumber *int `json:"season_number"`
			EpisodeCount int  `json:"episode_count"`
		}{ip(s[0]), s[1]})
	}
	return t
}

func TestEpisodeNumber(t *testing.T) {
	eq(t, episodeNumber(got(), 1, 1), 1, "first")
	eq(t, episodeNumber(got(), 2, 3), 13, "10 + 3")
	eq(t, episodeNumber(got(), 0, 2), 0, "specials aren't counted")
}

// One Piece on TMDB: season 2 is episodes 62 to 77, not 1 to 16.
func TestNumbersRunOn(t *testing.T) {
	var show *Title
	json.Unmarshal([]byte(`{"id": "t37854", "tmdb_id": 37854, "number_of_episodes": 91, "last_episode_to_air": {"season_number": 3, "episode_number": 91},
		"seasons": [{"season_number": 0, "episode_count": 4}, {"season_number": 1, "episode_count": 61}, {"season_number": 2, "episode_count": 16}, {"season_number": 3, "episode_count": 14}]}`), &show)
	for _, c := range [][3]int{{1, 61, 61}, {2, 62, 62}, {3, 91, 91}, {2, 1, 62}, {1, 80, 80}, {2, 78, 0}, {3, 92, 0}, {0, 1, 0}} {
		n, _, _ := facts("tv", show, c[0], c[1], 0)
		eq(t, n, c[2], fmt.Sprintf("S%dE%d", c[0], c[1]))
	}
}

func TestFacts(t *testing.T) {
	n := func(s, e, span int) int { n, _, _ := facts("tv", got(), s, e, span); return n }
	eq(t, n(2, 10, 0), 20, "the last")
	eq(t, n(3, 1, 0), 0, "a season TMDB doesn't have: not counted, not completed")
	eq(t, n(2, 11, 0), 0, "past the season's end")
	eq(t, n(1, 15, 0), 15, "season 1 past its end: numbered from the start")
	eq(t, n(1, 21, 0), 0, "but not past the show's end")
	eq(t, n(2, 5, 1), 16, "S02E05-E06 in one file")
	eq(t, n(2, 10, 3), 20, "a span past the end stops at the end")
	eq(t, n(0, 1, 0), 0, "specials")
	_, total, minutes := facts("tv", got(), 1, 1, 0)
	eq(t, [2]int{total, minutes}, [2]int{20, 57}, "total and minutes")
	mn, mt, mm := facts("movie", &Title{Runtime: 139}, 0, 0, 0)
	eq(t, [3]int{mn, mt, mm}, [3]int{1, 1, 139}, "a movie")
}

func body(s string) map[string]json.RawMessage {
	var m map[string]json.RawMessage
	json.Unmarshal([]byte(s), &m)
	return m
}

func TestReadPlay(t *testing.T) {
	p, err := readPlay("watched", "tv", body(`{"season": 2, "episode": 5, "watched_at": "2025-01-02T20:00:00Z", "ids": {"tmdb": 1399, "kitsu": "7442"}}`))
	if err != nil {
		t.Fatal(err)
	}
	eq(t, [2]int{p.season, p.episode}, [2]int{2, 5}, "numbers")
	eq(t, p.at.Equal(time.Date(2025, 1, 2, 20, 0, 0, 0, time.UTC)), true, "watched_at")
	eq(t, p.ids, map[string]string{"tmdb": "1399", "kitsu": "7442"}, "ids as numbers or text")
	for _, bad := range []string{`{"season": 1}`, `{"season": 1, "episode": 1.5}`, `{"season": true, "episode": 1}`,
		`{"season": 1, "episode": 1, "watched_at": "yesterday"}`, `{"season": 1, "episode": 1, "watched_at": "2025-01-02T20:00:00"}`,
		`{"season": 1, "episode": 1, "aired": "2025-13-45"}`, `{"season": 1, "episode": 1, "numbering": "hama"}`,
		`{"season": 1, "episode": 1, "ids": {"anidb": "abc"}}`, `{"season": 1, "episode": 1, "ids": {"plex": "1"}}`,
		`{"season": 1, "episode": 1, "year": 3000}`, `{"season": 1, "episode": 1, "span": 51}`} {
		if _, err := readPlay("watched", "tv", body(bad)); err == nil {
			t.Errorf("accepted %s", bad)
		}
	}
	future, _ := readPlay("watched", "movie", body(`{"watched_at": "2999-01-01T00:00:00Z"}`))
	eq(t, future.at.After(time.Now()), false, "a clock running fast counts as now")

	r, err := readPlay("rating", "tv", body(`{"score": 8.5, "rated_at": "2025-01-02T20:00:00Z"}`)) // no episode needed
	if err != nil {
		t.Fatal(err)
	}
	eq(t, [2]any{r.score, r.at.Year()}, [2]any{8.5, 2025}, "a rating")
	for _, bad := range []string{`{}`, `{"score": 0}`, `{"score": 8.3}`, `{"score": 11}`, `{"score": "8"}`, `{"score": 8, "rated_at": "now"}`} {
		if _, err := readPlay("rating", "movie", body(bad)); err == nil {
			t.Errorf("rating accepted %s", bad)
		}
	}
	w, err := readPlay("watchlist", "tv", body(`{"added_at": "2024-05-01T00:00:00Z"}`))
	if err != nil || w.at.Year() != 2024 {
		t.Fatal("watchlist", err)
	}
}

func TestIsAnime(t *testing.T) {
	anim := []struct {
		ID   int    `json:"id"`
		Name string `json:"name"`
	}{{16, "Animation"}}
	drama := []struct {
		ID   int    `json:"id"`
		Name string `json:"name"`
	}{{18, "Drama"}}
	eq(t, isAnime(&Title{Genres: anim, OriginalLanguage: "ja"}), true, "Japanese animation")
	eq(t, isAnime(&Title{Genres: anim, OriginalLanguage: "en", OriginCountry: []string{"JP"}}), true, "made in Japan")
	eq(t, isAnime(&Title{Genres: anim, OriginalLanguage: "en", OriginCountry: []string{"US"}}), false, "Western animation")
	eq(t, isAnime(&Title{Genres: drama, OriginalLanguage: "ja"}), false, "Japanese live action")
}

func TestMatchAired(t *testing.T) {
	eps := []Episode{{"2011-04-17", 1, 1, "Winter Is Coming"}, {"2011-04-24", 1, 2, "The Kingsroad"},
		{"2012-04-01", 2, 1, "The North Remembers"}, {"2012-04-01", 2, 2, "The Night Lands"},
		{"2012-04-08", 2, 3, "What Is Dead May Never Die"}, {"", 2, 4, "No date yet"}, {"2011-04-24", 0, 1, "Inside the Episode"}}
	sortEpisodes(eps)
	m := func(aired, name string, s, e int) [3]any {
		a, b, ok := matchAired(eps, aired, name, s, e)
		return [3]any{a, b, ok}
	}
	eq(t, m("2012-04-08", "", 1, 3), [3]any{2, 3, true}, "AniDB-style S01E03 of the second entry")
	eq(t, m("2012-04-09", "", 1, 3), [3]any{2, 3, true}, "a day off (time zones)")
	eq(t, m("2011-04-24", "", 5, 5), [3]any{1, 2, true}, "a regular episode beats a special on the same day")
	eq(t, m("2012-04-01", "the night lands!", 9, 9), [3]any{2, 2, true}, "same day: the title decides")
	eq(t, m("2012-04-01", "", 2, 2), [3]any{2, 2, true}, "same day, no title: the same numbers")
	eq(t, m("2012-04-01", "", 7, 7), [3]any{2, 1, true}, "else the first that day")
	eq(t, m("2015-01-01", "", 1, 1)[2], false, "nothing aired then")
}

func group(name string, eps ...[2]*int) OrderGroup {
	g := OrderGroup{Name: name}
	for _, e := range eps {
		g.Episodes = append(g.Episodes, struct {
			Season  *int `json:"season"`
			Episode *int `json:"episode"`
		}{e[0], e[1]})
	}
	return g
}

func TestOrderMap(t *testing.T) {
	e := func(s, n int) [2]*int { return [2]*int{ip(s), ip(n)} }
	groups := []OrderGroup{group("Specials", e(0, 1)), group("Season 1", e(1, 1), e(1, 2)),
		group("Season 2", [2]*int{nil, nil}, e(2, 1)), group("Story arcs", e(1, 1))}
	eq(t, orderMap(groups, false), map[[2]int][2]int{{0, 1}: {0, 1}, {1, 1}: {1, 1}, {1, 2}: {1, 2}, {2, 1}: unlinked, {2, 2}: {2, 1}},
		"unmatched episodes keep their place, unlinked; groups that aren't seasons are left out")
	eq(t, orderMap(groups[1:3], true), map[[2]int][2]int{{1, 1}: {1, 1}, {1, 2}: {1, 2}, {1, 3}: unlinked, {1, 4}: {2, 1}}, "absolute: one long season 1")
}

func TestTmdbEpisodeByTitle(t *testing.T) { // Ninjago: TheTVDB's season 15 is TMDB's 16, dated differently
	var show Title
	json.Unmarshal([]byte(`{"id": "t777003", "tmdb_id": 777003, "number_of_episodes": 50, "seasons": [{"season_number": 14, "episode_count": 4},
		{"season_number": 15, "episode_count": 16}, {"season_number": 16, "episode_count": 30}]}`), &show)
	orders.put(orderKey{777003, "tvdb-default"}, map[[2]int][2]int{})
	seasonsCache.put(777003, []Episode{{"2021-04-04", 15, 1, "A Big Splash"}, {"2022-05-20", 16, 5, "Quittin' Time"}, {"2022-10-01", 16, 18, "The Coming of the King"},
		{"2022-10-01", 16, 19, "Recap"}, {"2022-10-01", 16, 20, "Recap"}, {"2022-10-01", 16, 21, "Episode 21"}, {"2022-01-01", 0, 1, "Quittin Time"}, {"2022-01-01", 0, 2, "Bloopers"}})
	for _, c := range []struct {
		season, episode         int
		aired, title, numbering string
		want                    [3]any
	}{
		{15, 18, "2022-09-17", "The Coming of the King", "tvdb-default", [3]any{16, 18, true}},
		{15, 18, "", "the coming of the king!", "", [3]any{16, 18, true}},
		{15, 5, "", "Quittin\u2019 Time", "tvdb-default", [3]any{16, 5, true}}, // the regular one, not the special
		{15, 29, "", "Bloopers", "tvdb-default", [3]any{0, 2, true}},
		{15, 18, "", "The Coming of the King", "tmdb", [3]any{16, 18, true}}, // TMDB's season 15 has 16
		{15, 3, "", "The Coming of the King", "tmdb", [3]any{0, 0, false}},   // TMDB has S15E03: kept as sent
		{15, 19, "", "Recap", "tvdb-default", [3]any{0, 0, false}},           // two of them
		{15, 21, "", "Episode 21", "tvdb-default", [3]any{0, 0, false}},      // says nothing
		{15, 22, "", "", "tvdb-default", [3]any{0, 0, false}},
	} {
		s, e, by, err := tmdbEpisode(&show, "k", c.season, c.episode, c.aired, c.title, c.numbering)
		if err != nil {
			t.Fatal(err)
		}
		if by == "" {
			s, e = 0, 0
		}
		eq(t, [3]any{s, e, by != ""}, c.want, fmt.Sprintf("S%02dE%02d %q %q", c.season, c.episode, c.title, c.numbering))
	}
}

func TestTmdbEpisodeOrder(t *testing.T) {
	show := &Title{TmdbID: 777001}
	orders.put(orderKey{777001, "tvdb-default"}, map[[2]int][2]int{{3, 1}: {2, 6}})
	seasonsCache.put(777001, []Episode{{"2012-05-13", 2, 7, ""}})
	te := func(s, e int, aired, numbering string) [3]any {
		a, b, by, err := tmdbEpisode(show, "k", s, e, aired, "", numbering)
		if err != nil {
			t.Fatal(err)
		}
		return [3]any{a, b, by != ""}
	}
	eq(t, te(3, 1, "2012-05-13", "tvdb-default"), [3]any{2, 6, true}, "TheTVDB numbering: its order first")
	eq(t, te(3, 1, "2012-05-13", ""), [3]any{2, 7, true}, "unknown numbering: the air date first")
	eq(t, te(3, 1, "", ""), [3]any{2, 6, true}, "no air date: TheTVDB's aired order")
	eq(t, te(3, 1, "", "tmdb")[2], false, "numbered by TMDB: kept as sent")
	eq(t, te(2, 7, "2012-05-13", "tvdb-default"), [3]any{2, 7, true}, "not in the order: the air date")
	eq(t, te(3, 1, "", "anidb")[2], false, "AniDB numbering: never TheTVDB's order")
}

func TestUnaired(t *testing.T) {
	var show, unknown Title
	json.Unmarshal([]byte(`{"id": "t777004", "tmdb_id": 777004, "number_of_episodes": 9, "last_episode_to_air": {"season_number": 2, "episode_number": 1},
		"seasons": [{"season_number": 0, "episode_count": 1}, {"season_number": 1, "episode_count": 4}, {"season_number": 2, "episode_count": 5}]}`), &show)
	unknown = show
	unknown.LastEpisodeToAir = nil
	seasonsCache.put(777004, []Episode{{"2099-01-01", 0, 1, ""}, {"2030-01-01", 1, 4, "a wrong date"}, {"2026-12-14", 2, 1, ""}, {"2026-12-21", 2, 2, ""}, {"2026-12-22", 2, 3, ""}, {"2026-12-28", 2, 4, ""}, {"", 2, 5, ""}})
	now := time.Date(2026, 12, 21, 12, 0, 0, 0, time.UTC)
	for _, c := range []struct {
		show *Title
		n    int
		want bool
	}{{&show, 4, false}, {&show, 5, false}, {&show, 6, false}, {&show, 7, false}, {&show, 8, true}, {&show, 9, true}, {&show, 10, false}, {&unknown, 8, true}, {&unknown, 9, false}} {
		_, yes, err := unaired(c.show, "k", c.n, now)
		eq(t, [2]any{yes, err}, [2]any{c.want, error(nil)}, fmt.Sprintf("episode %d", c.n))
	}
	titles.put([2]string{"tv", "777004"}, &unknown)
	metadbAPI = "http://127.0.0.1:1" // sending anything would fail
	seasonsCache.put(777004, []Episode{{"2099-01-01", 2, 4, ""}})
	out, err := (&server{}).place("tv", "777004", "k", &play{season: 2, episode: 4, numbering: "tmdb", at: time.Now()})
	eq(t, [3]any{out["unaired"], out["note"], err}, [3]any{true, "it hasn't aired yet on TMDB (2099-01-01); it's sent once it has", error(nil)}, "not sent")
}

func TestOnlyOnTvdb(t *testing.T) { // TheTVDB: 14 episodes in seasons 1 and 2; TMDB: 12. Extra: S01E13-14 and S02E05-06.
	var show Title
	json.Unmarshal([]byte(`{"id": "t777002", "tmdb_id": 777002, "number_of_episodes": 24, "seasons": [{"season_number": 0, "episode_count": 3},
		{"season_number": 1, "episode_count": 12}, {"season_number": 2, "episode_count": 12}]}`), &show)
	order := map[[2]int][2]int{{0, 1}: {0, 1}}
	for e := 1; e <= 12; e++ {
		order[[2]int{1, e}] = [2]int{1, e}
		if e < 5 {
			order[[2]int{2, e}] = [2]int{2, e}
		} else {
			order[[2]int{2, e + 2}] = [2]int{2, e}
		}
	}
	for _, x := range [][2]int{{1, 13}, {1, 14}, {2, 5}, {2, 6}} {
		order[x] = unlinked
	}
	order[[2]int{1, 3}] = unlinked // on TMDB too, but MetaDB couldn't link it: another date and title
	orders.put(orderKey{777002, "tvdb-default"}, order)
	titles.put([2]string{"tv", "777002"}, &show)
	seasonsCache.put(777002, []Episode{{"2020-01-01", 1, 1, ""}})
	for _, c := range []struct {
		season, episode int
		numbering       string
		want            bool
	}{
		{1, 13, "tvdb-default", true}, {1, 14, "tvdb-default", true}, {2, 5, "tvdb-default", true}, {2, 6, "tvdb-default", true},
		{2, 5, "", true}, {2, 5, "tmdb", false}, {1, 3, "tvdb-default", false}, {2, 13, "tvdb-default", false}, // past TMDB's season: not counted anyway
		{2, 5, "tvdb-dvd", false}, {1, 15, "tvdb-default", false}, // not in TheTVDB's order: numbered some other way
	} {
		orders.put(orderKey{777002, "tvdb-dvd"}, map[[2]int][2]int{}) // MetaDB doesn't have this order: the number is kept
		got, err := onlyOnTvdb(&show, "k", c.season, c.episode, c.numbering)
		eq(t, [2]any{got, err}, [2]any{c.want, error(nil)}, fmt.Sprintf("S%02dE%02d %q", c.season, c.episode, c.numbering))
	}

	var logged string
	fake := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)
		logged = string(body)
		w.Write([]byte(`{"status": "watching", "progress": 17}`))
	}))
	defer fake.Close()
	metadbAPI = fake.URL
	watch := func(season, episode int) map[string]any {
		out, err := (&server{}).place("tv", "777002", "k", &play{season: season, episode: episode, aired: "2021-06-06", numbering: "tvdb-default", at: time.Now()})
		if err != nil {
			t.Fatal(err)
		}
		return out
	}
	for _, e := range [][2]int{{1, 13}, {2, 5}} {
		out := watch(e[0], e[1])
		eq(t, [2]any{out["note"], out["uncountable"]}, [2]any{"TheTVDB has this episode but TMDB doesn't, and MetaDB counts TMDB's episodes", true}, "an extra")
	}
	eq(t, logged, "", "nothing sent for them")
	look := func(p *play) map[string]any {
		out, err := (&server{}).place("tv", "777002", "k", p)
		if err != nil {
			t.Fatal(err)
		}
		return out["matched"].(map[string]any)
	}
	m := look(&play{season: 2, episode: 7, numbering: "tvdb-default", look: true})
	eq(t, [4]any{m["title_by"], m["episode_by"], m["season"], m["episode"]}, [4]any{"tmdb", "tvdb-order", 2, 5}, "how it's matched")
	m = look(&play{season: 2, episode: 3, numbering: "tmdb", look: true})
	eq(t, [3]any{m["episode_by"], m["season"], m["episode"]}, [3]any{"number", 2, 3}, "kept as numbered")
	eq(t, logged, "", "looking saves nothing")
	for ref, want := range map[string]string{"1399": "tmdb", "t87": "metadb", "tvdb-1": "tvdb", "imdb-tt1": "imdb", "anidb-1": "anidb", "search": "name"} {
		eq(t, titleBy(ref), want, ref)
	}
	watch(2, 7)
	eq(t, strings.Contains(logged, `{"number":17}]`), true, "TheTVDB's S02E07 is TMDB's S02E05: the 17th")
}

func TestTargetEpisode(t *testing.T) { // the README examples of github.com/anibridge/anibridge-mappings
	eq(t, targetEpisode("1-12", 4), 5, "plain")
	eq(t, targetEpisode("13-", 0), 13, "open")
	eq(t, targetEpisode("1-6,8-13", 6), 8, "skips 7")
	eq(t, targetEpisode("14-|2", 0), 15, "two target episodes each: through the second")
	eq(t, targetEpisode("1-|-2", 3), 2, "two source episodes make one")
	eq(t, targetEpisode("1-3", 5), 0, "past the end")
}

func useMappings(t *testing.T, s string) {
	t.Helper()
	m, err := loadMappings(strings.NewReader(s))
	if err != nil {
		t.Fatal(err)
	}
	mappings.Store(&m)
}

func TestAniBridgeMappings(t *testing.T) {
	useMappings(t, `{"$meta": {"version": "3.0.3"},
		"anidb:5:R": {"tmdb_show:1399:s2": {"1-10": "1-10"}, "mal:9": {"1-10": "1-10"}},
		"anidb:5:S": {"tmdb_show:1399:s0": {"1": null}},
		"anidb:7:R": {"tmdb_movie:550": {"1": "1"}},
		"tvdb_show:81189:s3": {"tmdb_show:1396:s3": {"1-13": "1-13"}},
		"anilist:20": {"tmdb_show:46260:s1": {"1-52": "1-52"}},
		"kitsu:1": {"tmdb_show:1:s1": {"1": "1"}},
		"anidb:8:R": {"mal:3": {}}}`)
	var kept []string
	for k := range *mappings.Load() {
		kept = append(kept, k)
	}
	eq(t, len(kept), 5, "only what's used is kept: "+strings.Join(kept, ", "))
	eq(t, len((*mappings.Load())["anidb:5:R"]), 1, "only TMDB targets")
	eq(t, *mapNumbering("tv", []string{"tvdb_show:1:s1", "anidb:5:R"}, 3), Mapped{TmdbID: 1399, Season: 2, Episode: 3}, "the first known numbering wins")
	eq(t, mapNumbering("tv", []string{"anidb:5:S"}, 1).Skip, true, "no TMDB counterpart")
	eq(t, mapNumbering("tv", []string{"anidb:5:R"}, 11) == nil, true, "outside the mapped range")
	eq(t, *mapNumbering("movie", []string{"anidb:7:R"}, 0), Mapped{TmdbID: 550}, "a movie")
	eq(t, mapNumbering("tv", []string{"anidb:7:R"}, 1) == nil, true, "a movie mapping isn't a show's")
}

func TestDescriptors(t *testing.T) {
	ids := map[string]string{"tmdb": "1399", "tvdb": "121361", "anidb": "5"}
	eq(t, descriptors("tv", ids, 2, ""), []string{"tvdb_show:121361:s2", "tmdb_show:1399:s2"}, "unknown numbering")
	eq(t, descriptors("tv", ids, 2, "tmdb"), []string{"tmdb_show:1399:s2"}, "TMDB")
	eq(t, descriptors("tv", ids, 0, "anidb"), []string{"anidb:5:S"}, "AniDB specials")
	eq(t, descriptors("tv", ids, 2, "tvdb-absolute") == nil, true, "AniBridge has TheTVDB's aired seasons only")
	eq(t, descriptors("movie", ids, 0, ""), []string{"anidb:5:R"}, "movie")
	eq(t, descriptors("tv", nil, 1, "") == nil, true, "no ids")
	eq(t, descriptors("tv", map[string]string{"anidb": "10944", "anilist": "20958", "mal": "25777"}, 1, "anidb"),
		[]string{"anidb:10944:R", "anilist:20958", "mal:25777"}, "per-entry numbering")
	eq(t, descriptors("tv", map[string]string{"anilist": "20958"}, 0, "anidb") == nil, true, "AniList lists specials as their own entries")
}

func TestAnimeSites(t *testing.T) {
	useMappings(t, `{"anilist:16498": {"tmdb_show:1429:s1": {"1-25": "1-25"}}}`)
	idx, err := loadAnimeAPI([]byte(`[
		{"title": "Attack on Titan Season 2", "kitsu": 8671, "simkl": 609340, "myanimelist": 25777, "anilist": 20958, "anidb": 10944,
		 "themoviedb": 1429, "themoviedb_type": "tv"},
		{"title": "A movie", "kitsu": 1, "themoviedb": 550, "themoviedb_type": "movie"},
		{"title": "Unknown on TMDB", "simkl": 5, "themoviedb": null},
		"not a record"]`))
	if err != nil {
		t.Fatal(err)
	}
	animeAPI.Store(&idx)
	id, _ := fromAnimeSites("tv", map[string]string{"anilist": "16498"})
	eq(t, id, 1429, "AniBridge's mappings first")
	id, ids := fromAnimeSites("tv", map[string]string{"kitsu": "8671"})
	eq(t, id, 1429, "animeApi")
	eq(t, ids, map[string]string{"kitsu": "8671", "anidb": "10944", "anilist": "20958", "mal": "25777"}, "the ids animeApi adds")
	id, _ = fromAnimeSites("tv", map[string]string{"simkl": "609340"})
	eq(t, id, 1429, "SIMKL")
	id, _ = fromAnimeSites("tv", map[string]string{"kitsu": "1"})
	eq(t, id, 0, "a movie's ids don't make a show")
	id, _ = fromAnimeSites("movie", map[string]string{"kitsu": "1"})
	eq(t, id, 550, "a movie")
	id, _ = fromAnimeSites("tv", map[string]string{"simkl": "5"})
	eq(t, id, 0, "no TMDB id: found by title instead")
	obj, err := loadAnimeAPI([]byte(`{"a": {"kitsu": 2, "themoviedb": 9, "themoviedb_type": "tv"}}`))
	eq(t, err == nil && obj["kitsu:2"].tmdb == 9, true, "an object of records works too")
}

// MetaDB's API as the writes see it: ratings newest first, 2 a page; what was sent.
func TestWrites(t *testing.T) {
	ratings := []map[string]any{{"id": "m2", "score": 7, "rated_at": "2026-06-01T00:00:00Z"}, {"id": "m1", "score": 5, "rated_at": "2020-01-01T00:00:00Z"},
		{"id": "m3", "score": 6, "rated_at": "2019-01-01T00:00:00Z"}}
	var sent []string
	fake := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)
		sent = append(sent, r.Method+" "+r.URL.RequestURI()+" "+string(body))
		switch {
		case r.URL.Path == "/api/v1/me/ratings":
			page, _ := strconv.Atoi(r.URL.Query().Get("page"))
			end := min(len(ratings), page*2)
			json.NewEncoder(w).Encode(map[string]any{"total_pages": (len(ratings) + 1) / 2, "results": ratings[(page-1)*2 : end]})
		case r.URL.Path == "/api/v1/me/watched/movie/m9":
			w.Write([]byte(`{"status": "completed", "progress": 1}`))
		case r.URL.Path == "/api/v1/me/watched/tv/t5" && r.Method == "PUT":
			w.Write([]byte(`{"status": "watching", "progress": 3, "episodes": [1, 2, 3]}`))
		case r.URL.Path == "/api/v1/me/watched/movie/m8":
			w.Write([]byte(`{"status": ""}`))
		default:
			w.WriteHeader(204)
		}
	}))
	defer fake.Close()
	metadbAPI = fake.URL
	at := func(y int) time.Time { return time.Date(y, 1, 1, 0, 0, 0, 0, time.UTC) }
	key := "mdb_writes"

	saved, err := rate(key, "movie", &Title{ID: "m1"}, 8, at(2025))
	eq(t, [2]any{saved, err}, [2]any{true, error(nil)}, "newer than MetaDB's 2020 rating")
	eq(t, len(sent), 3, "all of MetaDB's ratings read (2 pages), then one PUT")
	eq(t, sent[2], `PUT /api/v1/movie/m1/rating {"score":8}`, "the rating sent")
	saved, _ = rate(key, "movie", &Title{ID: "m2"}, 9, at(2025))
	eq(t, saved, false, "MetaDB's own rating of June 2026 is newer")
	saved, _ = rate(key, "movie", &Title{ID: "m1"}, 8, at(2027))
	eq(t, saved, false, "the same score again")
	ratings = append([]map[string]any{{"id": "m4", "score": 3, "rated_at": "2026-12-01T00:00:00Z"}}, ratings...) // rated on the site since
	sent = nil
	saved, _ = rate(key, "movie", &Title{ID: "m4"}, 9, at(2025))
	eq(t, [2]any{saved, len(sent)}, [2]any{false, 1}, "the new site rating is found reading one page only, and it's newer")

	sent = nil
	var show Title
	json.Unmarshal([]byte(`{"id": "t5", "tmdb_id": 5, "number_of_episodes": 10, "seasons": [{"season_number": 1, "episode_count": 10}]}`), &show)
	n, err := markWatched(key, "tv", &show, 1, 3, at(2025), 0)
	eq(t, [2]any{*n, err}, [2]any{3, error(nil)}, "MetaDB's count")
	eq(t, sent[0], `PUT /api/v1/me/watched/tv/t5 {"episodes":[{"number":1},{"number":2},{"number":3}],"watched_at":"2025-01-01T00:00:00Z"}`, "S01E03 and those before")
	markWatched(key, "tv", &show, 1, 5, at(2026), 0)
	markWatched(key, "tv", &show, 1, 2, at(2026), 0)
	eq(t, []string{sent[1], sent[2]}, []string{`PUT /api/v1/me/watched/tv/t5 {"episodes":[{"number":4},{"number":5}],"watched_at":"2026-01-01T00:00:00Z"}`,
		`PUT /api/v1/me/watched/tv/t5 {"episodes":[{"number":2}],"watched_at":"2026-01-01T00:00:00Z"}`}, "then only what's new, and always the play itself")

	ok, _ := addToWatchlist(key, "movie", &Title{ID: "m9"})
	eq(t, ok, false, "watched: not put on the watchlist")
	sent = nil
	ok, _ = addToWatchlist(key, "movie", &Title{ID: "m8"})
	eq(t, [2]any{ok, sent[len(sent)-1]}, [2]any{true, "PUT /api/v1/me/watchlist/movie/m8 "}, "added")
}

// A show MetaDB doesn't have costs one request, not one for each of its episodes.
func TestMissingOnce(t *testing.T) {
	asked := 0
	fake := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		asked++
		if strings.Contains(r.URL.Path, "/search/") {
			w.Write([]byte(`{"results": []}`))
			return
		}
		w.WriteHeader(404)
		w.Write([]byte(`{"error": {"code": "not_found", "message": "No such title."}}`))
	}))
	defer fake.Close()
	metadbAPI = fake.URL
	for range 3 {
		if _, err := title("tv", "tvdb-99999", "mdb_x"); err == nil || err.Error() != "No such title." {
			t.Fatal(err)
		}
		if _, err := identify("tv", "Nobody Has This", 2020, "2020-01-01", "mdb_x"); err == nil {
			t.Fatal("found it")
		}
	}
	eq(t, asked, 2, "requests")
}

// TheTVDB not answering MetaDB: what the date places still counts, nothing is guessed, and "none" isn't remembered.
func TestTvdbNotAnswering(t *testing.T) {
	down := true
	api := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if down {
			w.WriteHeader(404)
			w.Write([]byte(`{"error":{"code":"tvdb_unavailable","message":"x"}}`))
			return
		}
		w.Write([]byte(`{"order":{"groups":[{"name":"Season 3","episodes":[{"season":2,"episode":6}]}]}}`))
	}))
	defer api.Close()
	defer func(was string) { metadbAPI = was }(metadbAPI)
	metadbAPI = api.URL
	show := &Title{ID: "t777009", TmdbID: 777009}
	titles.put([2]string{"tv", "777009"}, show)
	seasonsCache.put(777009, []Episode{{"2012-05-13", 2, 7, ""}})
	s, e, by, err := tmdbEpisode(show, "k", 3, 1, "2012-05-13", "", "tvdb-default")
	eq(t, []any{s, e, by, err}, []any{2, 7, "date", nil}, "the air date places it")
	_, _, _, err = tmdbEpisode(show, "k", 3, 1, "", "", "tvdb-default")
	eq(t, err, errTvdbDown, "nothing else can")
	got, err := (&server{}).place("tv", "777009", "k", &play{season: 3, episode: 1, numbering: "tvdb-default"})
	eq(t, err, nil, "the sync goes on")
	eq(t, []any{got["progress"], got["uncountable"]}, []any{nil, false}, "not counted for now, and tried again")
	down = false
	s, e, by, err = tmdbEpisode(show, "k", 3, 1, "", "", "tvdb-default")
	eq(t, []any{s, e, by, err}, []any{2, 6, "tvdb-order", nil}, "asked again once it answers")
}

func TestPlainFold(t *testing.T) {
	for a, b := range map[string]string{"Amélie": "amelie", "Pokémon!": "POKEMON", "君の名は。": "君の名は", "Der Untergang": "deruntergang"} {
		if plainFold(a) != plainFold(b) || plainFold(a) == "" {
			t.Errorf("%q is %q, %q is %q", a, plainFold(a), b, plainFold(b))
		}
	}
	for name, generic := range map[string]bool{"Episode 5": true, "第5話": true, "12": true, "君の名は": false, "The Final": false} {
		if genericTitle.MatchString(plainFold(name)) != generic {
			t.Errorf("genericTitle(%q) should be %v", name, generic)
		}
	}
}

func TestMappingsAreTriedAgain(t *testing.T) {
	asked, loaded := 0, make(chan bool)
	fake := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if asked++; asked == 1 {
			w.WriteHeader(503)
		}
	}))
	defer fake.Close()
	defer func(d time.Duration) { retryFetch = d }(retryFetch)
	retryFetch = time.Millisecond
	go keepFetched("test", fake.URL, func(io.Reader) (int, error) { loaded <- true; return 1, nil })
	select {
	case <-loaded:
	case <-time.After(5 * time.Second):
		t.Fatal("not tried again")
	}
}
