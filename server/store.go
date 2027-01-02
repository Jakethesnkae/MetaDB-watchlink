package main

import (
	"fmt"
	"sync"
	"time"
)

// Writes, through MetaDB's public API with the caller's key: the same as ticking, rating or listing on the site.

const maxStep = 2000 // episodes MetaDB takes in one call

// markWatched logs a play: the nth episode of a show and those before it, as "episodes watched" counts them (MetaDB
// skips the ones already logged). The answer is how many are logged now; nil if the play isn't counted (a special,
// or an episode TMDB doesn't list).
func markWatched(key, media string, t *Title, season, episode int, at time.Time, span int) (*int, error) {
	if media == "tv" && t.TmdbID == 0 {
		return nil, &Fail{422, "no_episode_list", "This show has no TMDB record, so its episodes can't be counted.", ""}
	}
	n, _, _ := facts(media, t, season, episode, span)
	if n == 0 {
		return nil, nil
	}
	body := map[string]any{"watched_at": at.UTC().Format(time.RFC3339)}
	if media == "tv" {
		var eps []map[string]int
		from := max(1, n-maxStep+1)
		if before, ok := filled.get([2]string{key, t.ID}); ok { // those are logged: a 1,000-episode show's import would send each of them 1,000 times
			from = max(from, min(n, before+1))
		}
		for i := from; i <= n; i++ { // shortcut: past 2000 episodes only the last 2000 are filled in, enough for any show today
			eps = append(eps, map[string]int{"number": i})
		}
		body["episodes"] = eps
	}
	var w struct {
		Progress int `json:"progress"`
	}
	if err := apiCall("PUT", "/api/v1/me/watched/"+media+"/"+t.ID, key, body, &w); err != nil {
		return nil, err
	}
	if before, ok := filled.get([2]string{key, t.ID}); media == "tv" && (!ok || n > before) {
		filled.put([2]string{key, t.ID}, n)
	}
	return &w.Progress, nil
}

// filled: the episode up to which a show was last logged, per API key and title.
var filled = newCache[[2]string, int](20000)

// ratingBook: a key's ratings on MetaDB (title id → score and date), read once and then topped up from the newest.
type ratingBook struct {
	sync.Mutex
	byID   map[string]rated
	newest string
}

type rated struct {
	score float64
	at    time.Time
}

var books = struct {
	sync.Mutex
	m map[string]*ratingBook
}{m: map[string]*ratingBook{}}

// update reads ratings newest first until it reaches ones already known (all of them the first time).
// shortcut: a rating removed on the site after it was read still counts here until the server restarts.
func (b *ratingBook) update(key string) error {
	full := b.byID == nil
	if full {
		b.byID = map[string]rated{}
	}
	top := b.newest
	for page := 1; ; page++ {
		var res struct {
			TotalPages int `json:"total_pages"`
			Results    []struct {
				ID      string  `json:"id"`
				Score   float64 `json:"score"`
				RatedAt string  `json:"rated_at"`
			} `json:"results"`
		}
		if err := apiGet(fmt.Sprintf("/api/v1/me/ratings?page=%d", page), key, &res); err != nil {
			if full {
				b.byID = nil
			}
			return err
		}
		for _, r := range res.Results {
			if !full && r.RatedAt <= b.newest {
				b.newest = top
				return nil
			}
			at, _ := time.Parse(time.RFC3339Nano, r.RatedAt)
			b.byID[r.ID] = rated{r.Score, at}
			if r.RatedAt > top {
				top = r.RatedAt
			}
		}
		if page >= res.TotalPages || len(res.Results) == 0 {
			b.newest = top
			return nil
		}
	}
}

// rate saves a rating unless MetaDB has the same score, or one made later (on the site, or by another source).
func rate(key, media string, t *Title, score float64, at time.Time) (bool, error) {
	books.Lock()
	b := books.m[key]
	if b == nil {
		b = &ratingBook{}
		books.m[key] = b
	}
	books.Unlock()
	b.Lock()
	defer b.Unlock()
	if err := b.update(key); err != nil {
		return false, err
	}
	if old, ok := b.byID[t.ID]; ok && (old.score == score || !old.at.Before(at)) {
		return false, nil
	}
	if err := apiCall("PUT", "/api/v1/"+media+"/"+t.ID+"/rating", key, map[string]float64{"score": score}, nil); err != nil {
		return false, err
	}
	b.byID[t.ID] = rated{score, time.Now()} // MetaDB dates it now
	return true, nil
}

// addToWatchlist adds a title to the watchlist, as MetaDB's own Trakt import does: not once it's being watched or
// was watched, since watching takes it off the watchlist.
func addToWatchlist(key, media string, t *Title) (bool, error) {
	var w struct {
		Status string `json:"status"`
	}
	if err := apiGet("/api/v1/me/watched/"+media+"/"+t.ID, key, &w); err != nil {
		return false, err
	}
	if w.Status != "" {
		return false, nil
	}
	return true, apiCall("PUT", "/api/v1/me/watchlist/"+media+"/"+t.ID, key, nil, nil)
}
