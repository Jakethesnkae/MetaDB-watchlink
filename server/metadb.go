package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"sync"
	"time"
)

// Titles, seasons, episode orders and search results, through MetaDB's public API with the caller's key.

// Fail is an answer to send instead of a result: MetaDB's own error codes where it gave one.
type Fail struct {
	Status     int
	Code       string
	Message    string
	RetryAfter string
}

func (f *Fail) Error() string { return f.Message }

var client = &http.Client{Timeout: 30 * time.Second}

// apiGet decodes a GET from MetaDB's API into out. MetaDB's refusals (400, 401, 403, 404, 429) are passed on.
func apiGet(path, key string, out any) error { return apiCall("GET", path, key, nil, out) }

// apiCall sends in (if not nil) as JSON and decodes the answer into out (if not nil).
func apiCall(method, path, key string, in, out any) error {
	var send io.Reader
	if in != nil {
		b, err := json.Marshal(in)
		if err != nil {
			return err
		}
		send = bytes.NewReader(b)
	}
	req, err := http.NewRequest(method, metadbAPI+path, send)
	if err != nil {
		return err
	}
	req.Header.Set("Authorization", "Bearer "+key)
	if in != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	res, err := client.Do(req)
	if err != nil {
		return &Fail{502, "metadb_unavailable", "MetaDB's API can't be reached: " + err.Error(), ""}
	}
	defer res.Body.Close()
	body, err := io.ReadAll(io.LimitReader(res.Body, 64<<20))
	if err != nil {
		return &Fail{502, "metadb_unavailable", "MetaDB's API can't be reached: " + err.Error(), ""}
	}
	switch res.StatusCode {
	case 200, 204:
	case 400, 401, 403, 404, 429:
		var e struct {
			Error struct{ Code, Message string } `json:"error"`
		}
		json.Unmarshal(body, &e)
		f := &Fail{res.StatusCode, e.Error.Code, e.Error.Message, res.Header.Get("Retry-After")}
		if f.Code == "" {
			f.Code = "error"
		}
		if f.Message == "" {
			f.Message = "MetaDB refused the request."
		}
		return f
	default:
		return &Fail{502, "metadb_unavailable", fmt.Sprintf("MetaDB's API answered %d.", res.StatusCode), ""}
	}
	if out == nil {
		return nil
	}
	if err := json.Unmarshal(body, out); err != nil {
		return &Fail{502, "metadb_unavailable", "MetaDB's API can't be reached: " + err.Error(), ""}
	}
	return nil
}

// Title is what's used of a movie or show from MetaDB's API (TMDB's fields, plus MetaDB's id).
type Title struct {
	ID               string   `json:"id"`
	TmdbID           int      `json:"tmdb_id"`
	Title            string   `json:"title"`
	Name             string   `json:"name"`
	PosterPath       *string  `json:"poster_path"`
	ReleaseDate      string   `json:"release_date"`
	FirstAirDate     string   `json:"first_air_date"`
	Runtime          int      `json:"runtime"`
	NumberOfEpisodes int      `json:"number_of_episodes"`
	EpisodeRunTime   []int    `json:"episode_run_time"`
	OriginalLanguage string   `json:"original_language"`
	OriginCountry    []string `json:"origin_country"`
	LastEpisodeToAir *struct {
		Runtime int `json:"runtime"`
		Season  int `json:"season_number"`
		Episode int `json:"episode_number"`
	} `json:"last_episode_to_air"`
	Seasons []struct {
		SeasonNumber *int `json:"season_number"`
		EpisodeCount int  `json:"episode_count"`
	} `json:"seasons"`
	ExternalIDs struct { // only passed on, so any shape will do
		Imdb any `json:"imdb_id"`
		Tvdb any `json:"tvdb_id"`
	} `json:"external_ids"`
	Genres []struct {
		ID   int    `json:"id"`
		Name string `json:"name"`
	} `json:"genres"`
}

func (t *Title) DisplayName() string {
	if t.Title != "" {
		return t.Title
	}
	return t.Name
}

func (t *Title) Date() string {
	if t.ReleaseDate != "" {
		return t.ReleaseDate
	}
	return t.FirstAirDate
}

// cache keeps answers for ttl (TMDB data: an import of one show's 500 episodes then costs one API call, not 500).
type cache[K comparable, V any] struct {
	mu   sync.Mutex
	m    map[K]entry[V]
	ttl  time.Duration
	most int // a rough cap; the entries are small
}

type entry[V any] struct {
	until time.Time
	v     V
}

func newCache[K comparable, V any](most int) *cache[K, V] {
	return &cache[K, V]{m: map[K]entry[V]{}, ttl: 6 * time.Hour, most: most}
}

func (c *cache[K, V]) get(k K) (V, bool) {
	c.mu.Lock()
	defer c.mu.Unlock()
	e, ok := c.m[k]
	if !ok || time.Now().After(e.until) {
		var zero V
		return zero, false
	}
	return e.v, true
}

func (c *cache[K, V]) put(k K, v V) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if len(c.m) > c.most {
		c.m = map[K]entry[V]{}
	}
	c.m[k] = entry[V]{time.Now().Add(c.ttl), v}
}

var titles = newCache[[2]string, *Title](20000)

func title(media, ref, key string) (*Title, error) {
	if t, ok := titles.get([2]string{media, ref}); ok {
		return t, nil
	}
	if f, ok := missing.get([2]string{media, ref}); ok {
		return nil, f
	}
	t := &Title{}
	if err := apiGet("/api/v1/"+media+"/"+ref, key, t); err != nil {
		if f, ok := err.(*Fail); ok && f.Status == 404 {
			missing.put([2]string{media, ref}, f)
		}
		return nil, err
	}
	titles.put([2]string{media, ref}, t)
	return t, nil
}

// missing: the titles MetaDB doesn't have, and searches: what it found by name. Both for an hour, so a show it doesn't
// have costs one request, not one for each of its episodes.
var (
	missing  = brief(newCache[[2]string, *Fail](5000))
	searches = brief(newCache[[2]string, []SearchResult](5000))
)

func brief[K comparable, V any](c *cache[K, V]) *cache[K, V] {
	c.ttl = time.Hour
	return c
}

// isAnime: animation made in Japan, by TMDB's genres, original language and country of origin.
func isAnime(t *Title) bool {
	animated := false
	for _, g := range t.Genres {
		animated = animated || g.ID == 16 || plainFold(g.Name) == "animation"
	}
	japan := t.OriginalLanguage == "ja"
	for _, c := range t.OriginCountry {
		japan = japan || c == "JP"
	}
	return animated && japan
}

// about is what a bot shows about the title it logged a play for.
func about(t *Title) map[string]any {
	var episodes, year any
	if t.NumberOfEpisodes > 0 {
		episodes = t.NumberOfEpisodes
	}
	if d := t.Date(); len(d) >= 4 {
		year = d[:4]
	}
	return map[string]any{"title": t.DisplayName(), "poster_path": t.PosterPath, "anime": isAnime(t), "episodes": episodes, "year": year}
}

// Episode is one TMDB episode as matching uses it.
type Episode struct {
	Aired   string
	Season  int
	Episode int
	Name    string
}

var seasonsCache = newCache[int, []Episode](5000)

// episodes lists every TMDB episode of the show (cached), regular seasons first so that on a tie a special loses.
func episodes(t *Title, key string) ([]Episode, error) {
	if eps, ok := seasonsCache.get(t.TmdbID); ok {
		return eps, nil
	}
	var eps []Episode
	for _, s := range t.Seasons {
		if s.SeasonNumber == nil || s.EpisodeCount == 0 {
			continue
		}
		var season struct {
			Episodes []struct {
				AirDate       string `json:"air_date"`
				EpisodeNumber *int   `json:"episode_number"`
				Name          string `json:"name"`
			} `json:"episodes"`
		}
		err := apiGet(fmt.Sprintf("/api/v1/tv/%d/season/%d", t.TmdbID, *s.SeasonNumber), key, &season)
		if f, ok := err.(*Fail); ok && f.Status == 404 {
			continue // listed in the show but not found: TMDB sometimes lags
		} else if err != nil {
			return nil, err
		}
		for _, e := range season.Episodes {
			if e.EpisodeNumber != nil {
				eps = append(eps, Episode{e.AirDate, *s.SeasonNumber, *e.EpisodeNumber, e.Name})
			}
		}
	}
	sortEpisodes(eps)
	seasonsCache.put(t.TmdbID, eps)
	return eps, nil
}

type orderKey struct {
	tmdb  int
	order string
}

var orders = newCache[orderKey, map[[2]int][2]int](5000)

// errTvdbDown: MetaDB couldn't get the show's TheTVDB order just now, which isn't the same as there being none.
var errTvdbDown = errors.New("TheTVDB isn't answering right now")

// tvdbOrder is orderMap of the show's TheTVDB order (cached); empty if MetaDB doesn't have it, errTvdbDown if it can't say.
func tvdbOrder(t *Title, order, key string) (map[[2]int][2]int, error) {
	if m, ok := orders.get(orderKey{t.TmdbID, order}); ok {
		return m, nil
	}
	var o struct {
		Order struct {
			Groups []OrderGroup `json:"groups"`
		} `json:"order"`
	}
	ask := []string{order}
	if order == "tvdb-default" {
		ask = []string{"tvdb-official", order} // MetaDB lists the aired order by TheTVDB's own name for it, "official"
	}
	var err error
	for _, name := range ask {
		err = apiGet(fmt.Sprintf("/api/v1/tv/%d/orders/%s", t.TmdbID, name), key, &o)
		if f, ok := err.(*Fail); !ok || f.Status != 404 {
			break
		}
	}
	if f, ok := err.(*Fail); ok && f.Code == "tvdb_unavailable" {
		return nil, errTvdbDown
	} else if ok && f.Status == 404 {
		o.Order.Groups = nil // MetaDB without TheTVDB, or a show TheTVDB doesn't have
	} else if err != nil {
		return nil, err
	}
	m := orderMap(o.Order.Groups, order == "tvdb-absolute")
	orders.put(orderKey{t.TmdbID, order}, m)
	return m, nil
}

// SearchResult is one of MetaDB's search results.
type SearchResult struct {
	ID            string `json:"id"`
	TmdbID        int    `json:"tmdb_id"`
	Name          string `json:"name"`
	Title         string `json:"title"`
	OriginalName  string `json:"original_name"`
	OriginalTitle string `json:"original_title"`
	FirstAirDate  string `json:"first_air_date"`
	ReleaseDate   string `json:"release_date"`
}

func search(media, q, key string) ([]SearchResult, error) {
	if r, ok := searches.get([2]string{media, q}); ok {
		return r, nil
	}
	var page struct {
		Results []SearchResult `json:"results"`
	}
	err := apiGet("/api/v1/search/"+media+"?"+url.Values{"q": {q}}.Encode(), key, &page)
	if err == nil {
		searches.put([2]string{media, q}, page.Results)
	}
	return page.Results, err
}
