package main

import (
	"fmt"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"
	"unicode"
)

// Which TMDB episode a play is. Media servers number episodes their own way: AniDB lists each anime season as its own
// entry numbered from 1, TheTVDB (and Sonarr's file names) often splits seasons differently from TMDB, some files are
// numbered absolutely. MetaDB counts by TMDB's seasons.

// episodeNumber: season s, episode e as the show's nth episode (1 = first), the count the site's "episodes watched"
// uses. Specials (season 0) aren't counted: 0.
func episodeNumber(t *Title, season, episode int) int {
	if season < 1 || episode < 1 {
		return 0
	}
	before, count, runsOn := 0, 0, false
	for _, s := range t.Seasons {
		switch {
		case s.SeasonNumber == nil:
		case *s.SeasonNumber == season:
			count = s.EpisodeCount
		case *s.SeasonNumber >= 1 && *s.SeasonNumber < season:
			before += s.EpisodeCount
		}
		if l := t.LastEpisodeToAir; l != nil && s.SeasonNumber != nil && *s.SeasonNumber == l.Season {
			runsOn = l.Season > 1 && s.EpisodeCount > 0 && l.Episode > s.EpisodeCount
		}
	}
	// TMDB numbers a few shows on from season to season: One Piece's season 2 is episodes 62 to 77, so its episode 62 is
	// the 62nd.
	if runsOn && episode > before && episode <= before+count {
		return episode
	}
	return before + episode
}

// unaired: whether a show's nth episode hasn't aired by now, and TMDB's date for it if it has one. One without a date
// counts as unaired only when it comes after the last episode that aired. A day's slack: it's already tomorrow somewhere.
func unaired(t *Title, key string, n int, now time.Time) (date string, yes bool, err error) {
	last := 0
	if l := t.LastEpisodeToAir; l != nil {
		last = episodeNumber(t, l.Season, l.Episode)
	}
	if n <= last {
		return "", false, nil // no need to read the seasons
	}
	eps, err := episodes(t, key)
	if err != nil {
		return "", false, err
	}
	for _, e := range eps {
		if e.Season > 0 && episodeNumber(t, e.Season, e.Episode) == n {
			return e.Aired, e.Aired > now.UTC().AddDate(0, 0, 1).Format("2006-01-02") || e.Aired == "" && last > 0, nil
		}
	}
	return "", false, nil
}

// facts: (nth episode, episodes in total or 0 if unknown, minutes per episode) for a play; nth is 0 if TMDB doesn't
// list that episode (a special, or not on TMDB yet), so nothing is counted rather than a guess. span: more episodes
// in the same file (S01E01-E02 is episode 1, span 1).
func facts(media string, t *Title, season, episode, span int) (n, total, minutes int) {
	if media == "movie" {
		return 1, 1, t.Runtime
	}
	total, listed := t.NumberOfEpisodes, false
	if len(t.EpisodeRunTime) > 0 {
		minutes = t.EpisodeRunTime[0]
	}
	if minutes == 0 && t.LastEpisodeToAir != nil {
		minutes = t.LastEpisodeToAir.Runtime
	}
	upTo := 0 // the season's last episode, counted from the show's first
	for _, s := range t.Seasons {
		if s.SeasonNumber != nil && *s.SeasonNumber >= 1 && *s.SeasonNumber <= season {
			upTo += s.EpisodeCount
			listed = listed || *s.SeasonNumber == season
		}
	}
	switch {
	case listed && episodeNumber(t, season, episode) <= upTo:
		n = episodeNumber(t, season, episode)
	case season == 1 && episode <= total:
		n = episode // numbered from the start (one long season on the server, several on TMDB)
	}
	if n > 0 && span > 0 {
		n += span
		if total > 0 && n > total {
			n = total
		}
	}
	return n, total, minutes
}

func sortEpisodes(eps []Episode) {
	sort.SliceStable(eps, func(i, j int) bool {
		a, b := eps[i], eps[j]
		if (a.Season == 0) != (b.Season == 0) {
			return b.Season == 0
		}
		if a.Season != b.Season {
			return a.Season < b.Season
		}
		return a.Episode < b.Episode
	})
}

// accents: so "Amelie" is "Amélie".
var accents = strings.NewReplacer("à", "a", "á", "a", "â", "a", "ã", "a", "ä", "a", "å", "a", "ā", "a", "ç", "c", "è", "e", "é", "e", "ê", "e", "ë", "e", "ē", "e",
	"ì", "i", "í", "i", "î", "i", "ï", "i", "ñ", "n", "ò", "o", "ó", "o", "ô", "o", "õ", "o", "ö", "o", "ø", "o", "ō", "o", "ù", "u", "ú", "u", "û", "u", "ü", "u", "ū", "u")

// plainFold: lower case letters and digits only, of any alphabet and without accents, to compare titles.
func plainFold(s string) string {
	var b strings.Builder
	for _, r := range accents.Replace(strings.ToLower(s)) {
		if unicode.IsLetter(r) || unicode.IsDigit(r) {
			b.WriteRune(r)
		}
	}
	return b.String()
}

// matchAired: TMDB's (season, episode) for the episode that first aired on aired (YYYY-MM-DD); a day either side if
// none did that day (time zones: anime often airs past midnight in Japan). Several the same day (a double premiere, a
// whole season released at once): the one with the same title, else the same numbers, else the first. ok false if
// nothing aired then.
func matchAired(eps []Episode, aired, name string, season, episode int) (s, e int, ok bool) {
	day, err := time.Parse("2006-01-02", aired)
	if err != nil {
		return 0, 0, false
	}
	var found []Episode
	for _, slack := range []float64{0, 1} {
		for _, ep := range eps {
			d, err := time.Parse("2006-01-02", ep.Aired)
			if err == nil && abs(d.Sub(day).Hours()/24) <= slack {
				found = append(found, ep)
			}
		}
		if len(found) > 0 {
			break
		}
	}
	if len(found) == 0 {
		return 0, 0, false
	}
	plain := plainFold(name)
	for _, pick := range []func(Episode) bool{
		func(x Episode) bool { return plain != "" && plainFold(x.Name) == plain },
		func(x Episode) bool { return x.Season == season && x.Episode == episode },
		func(x Episode) bool { return x.Episode == episode },
	} {
		for _, ep := range found {
			if pick(ep) {
				return ep.Season, ep.Episode, true
			}
		}
	}
	return found[0].Season, found[0].Episode, true
}

func abs(f float64) float64 {
	if f < 0 {
		return -f
	}
	return f
}

// TheTVDB's numbering (Sonarr's file names, Plex set to a TheTVDB order) through MetaDB's own episode orders, which
// match every TheTVDB episode to its TMDB season and episode. They exist when MetaDB has TheTVDB switched on.

var numberings = map[string]bool{"tmdb": true, "tvdb-default": true, "tvdb-dvd": true, "tvdb-absolute": true, "anidb": true}

// OrderGroup is a group of one of MetaDB's episode orders, its episodes in the order's order.
type OrderGroup struct {
	Name     string `json:"name"`
	Episodes []struct {
		Season  *int `json:"season"`
		Episode *int `json:"episode"`
	} `json:"episodes"`
}

var (
	trailingNumber = regexp.MustCompile(`(\d+)$`)
	specialsName   = regexp.MustCompile(`(?i)^specials?$`)
)

// unlinked: in an orderMap, an episode the order lists that MetaDB found no TMDB episode for.
var unlinked = [2]int{-1, -1}

// orderMap: {(season, episode) in an order: TMDB's (season, episode)}. An absolute order is one long season 1; others
// are grouped by season ("Season 2", "Specials"), numbered by position. Episodes not matched to TMDB are unlinked.
func orderMap(groups []OrderGroup, absolute bool) map[[2]int][2]int {
	if absolute {
		all := OrderGroup{Name: "Season 1"}
		for _, g := range groups {
			all.Episodes = append(all.Episodes, g.Episodes...)
		}
		groups = []OrderGroup{all}
	}
	out := map[[2]int][2]int{}
	for _, g := range groups {
		name := strings.TrimSpace(g.Name)
		season := -1
		if specialsName.MatchString(name) {
			season = 0
		} else if m := trailingNumber.FindStringSubmatch(name); m != nil {
			season, _ = strconv.Atoi(m[1])
		}
		if season < 0 {
			continue // a group that isn't a season: no numbers to map from
		}
		for i, e := range g.Episodes {
			out[[2]int{season, i + 1}] = unlinked
			if e.Season != nil && e.Episode != nil {
				out[[2]int{season, i + 1}] = [2]int{*e.Season, *e.Episode}
			}
		}
	}
	return out
}

// tmdbEpisode: TMDB's (season, episode) for a play. Numbered by a TheTVDB order: that order first, then the air date.
// Otherwise the air date first, then TheTVDB's aired order (most files are named by Sonarr, which uses it), unless
// the server said it numbers by TMDB. Numbered by AniDB (every season from 1): the air date. Last, the episode's title,
// if only one has it (TheTVDB and TMDB can disagree on both the season and the date). by: how it was found; empty if it wasn't.
// errTvdbDown if nothing else placed it and TheTVDB's order, which might have, can't be read right now.
func tmdbEpisode(t *Title, key string, season, episode int, aired, epTitle, numbering string) (s, e int, by string, err error) {
	byDate := func() (int, int, bool, error) {
		if aired == "" {
			return 0, 0, false, nil
		}
		eps, err := episodes(t, key)
		if err != nil {
			return 0, 0, false, err
		}
		s, e, ok := matchAired(eps, aired, epTitle, season, episode)
		return s, e, ok, nil
	}
	byOrder := func(order string) (int, int, bool, error) {
		m, err := tvdbOrder(t, order, key)
		if err != nil {
			return 0, 0, false, err
		}
		p, ok := m[[2]int{season, episode}]
		return p[0], p[1], ok && p != unlinked, nil
	}
	byTitle := func() (int, int, bool, error) {
		if name := plainFold(epTitle); name == "" || genericTitle.MatchString(name) {
			return 0, 0, false, nil
		}
		eps, err := episodes(t, key)
		if err != nil {
			return 0, 0, false, err
		}
		s, e, ok := matchTitle(eps, epTitle)
		return s, e, ok, nil
	}
	type step struct {
		by   string
		find func() (int, int, bool, error)
	}
	date, name := step{"date", byDate}, step{"title", byTitle}
	order := func(o string) step {
		return step{"tvdb-order", func() (int, int, bool, error) { return byOrder(o) }}
	}
	steps := []step{date, order("tvdb-default"), name}
	switch {
	case numbering == "anidb":
		steps = []step{date, name}
	case strings.HasPrefix(numbering, "tvdb"):
		steps = []step{order(numbering), date, name}
	case numbering == "tmdb":
		steps = []step{date}
		if n, _, _ := facts("tv", t, season, episode, 0); n == 0 && season > 0 { // TMDB doesn't have that number after all
			steps = append(steps, name)
		}
	}
	var down error
	for _, step := range steps {
		if s, e, ok, err := step.find(); err == errTvdbDown {
			down = err
		} else if err != nil {
			return 0, 0, "", err
		} else if ok {
			return s, e, step.by, nil
		}
	}
	return 0, 0, "", down
}

// genericTitle: a title (as plainFold gives it) that says no more than the number: "Episode 5", "Part 2", "12", "第5話".
var genericTitle = regexp.MustCompile(`^(episode|ep|part|chapter|第)?\d*(話|话|集|회|화)?$`)

// matchTitle: TMDB's (season, episode) for the only episode with that title; a special only if no regular one has it.
func matchTitle(eps []Episode, name string) (s, e int, ok bool) {
	plain := plainFold(name)
	for _, specials := range []bool{false, true} {
		var found []Episode
		for _, ep := range eps {
			if (ep.Season == 0) == specials && plainFold(ep.Name) == plain {
				found = append(found, ep)
			}
		}
		if len(found) > 0 {
			return found[0].Season, found[0].Episode, len(found) == 1
		}
	}
	return 0, 0, false
}

// onlyOnTvdb: for an episode nothing placed, whether its plain number would log another one: TheTVDB's order lists it
// unlinked, and the TMDB episode that number lands on is a different episode there. (Unlinked alone proves nothing:
// MetaDB also leaves one unlinked when TheTVDB's and TMDB's dates and titles disagree. And a number TheTVDB doesn't
// list isn't TheTVDB's.)
func onlyOnTvdb(t *Title, key string, season, episode int, numbering string) (bool, error) {
	if numbering == "tmdb" || numbering == "anidb" {
		return false, nil
	}
	if numbering == "" {
		numbering = "tvdb-default"
	}
	n, _, _ := facts("tv", t, season, episode, 0)
	if n == 0 {
		return false, nil
	}
	order, err := tvdbOrder(t, numbering, key)
	if err != nil || order[[2]int{season, episode}] != unlinked {
		return false, err
	}
	for _, p := range order {
		if p != unlinked && episodeNumber(t, p[0], p[1]) == n {
			return true, nil
		}
	}
	return false, nil
}

// Finding a title with no ids: MetaDB's own search, proven by air dates. Plex, Emby, Jellyfin and Silo usually know
// a title's TMDB, TheTVDB or IMDb id from their built-in metadata. When they don't (a local agent, an unmatched item),
// the title is looked up by name and year, and a show is only taken if the episode's air date is one of its own;
// otherwise the play is skipped rather than given to the wrong show.

var (
	found        = newCache[[3]string, string](20000)
	nameSuffix   = regexp.MustCompile(`\s*\([^)]*\)\s*$`)
	resultYearRe = regexp.MustCompile(`^\d{4}`)
)

func resultYear(r SearchResult) int {
	d := r.FirstAirDate
	if d == "" {
		d = r.ReleaseDate
	}
	y, _ := strconv.Atoi(resultYearRe.FindString(d))
	return y
}

// identify: the MetaDB id of the movie or show called name (from year, if not 0), or a Fail 404.
func identify(media, name string, year int, aired, key string) (string, error) {
	if trimmed := strings.TrimSpace(nameSuffix.ReplaceAllString(name, "")); trimmed != "" {
		name = trimmed // "The Office (US)", "Doctor Who (2005)": search without it
	}
	plain := plainFold(name)
	if plain == "" {
		return "", &Fail{400, "invalid_request", "name: the movie's or show's title, to look it up by", ""}
	}
	proven := func(ref string) (bool, error) {
		if media != "tv" || aired == "" {
			return true, nil
		}
		t, err := title("tv", ref, key)
		if err != nil {
			return false, err
		}
		eps, err := episodes(t, key)
		if err != nil {
			return false, err
		}
		_, _, ok := matchAired(eps, aired, "", 0, 0)
		return ok, nil
	}
	cached := [3]string{media, plain, strconv.Itoa(year)}
	if ref, ok := found.get(cached); ok {
		if ok, err := proven(ref); err != nil { // each play proves its own air date, even for a show found before
			return "", err
		} else if ok {
			return ref, nil
		}
	}
	q := name
	if len([]rune(q)) > 100 {
		q = string([]rune(q)[:100])
	}
	results, err := search(media, q, key)
	if err != nil {
		return "", err
	}
	if len(results) > 10 {
		results = results[:10]
	}
	named := func(r SearchResult) bool {
		for _, n := range []string{r.Name, r.Title, r.OriginalName, r.OriginalTitle} {
			if plainFold(n) == plain {
				return true
			}
		}
		return false
	}
	var near []SearchResult
	for _, r := range results {
		if r.TmdbID != 0 && r.ID != "" && (year == 0 || abs(float64(resultYear(r)-year)) <= 1) {
			near = append(near, r)
		}
	}
	sort.SliceStable(near, func(i, j int) bool { // same name, then same year, first
		ni, nj := named(near[i]), named(near[j])
		if ni != nj {
			return ni
		}
		return year != 0 && resultYear(near[i]) == year && resultYear(near[j]) != year
	})
	ref := ""
	if media == "tv" && aired != "" { // proof: this show aired an episode that day
		for i, r := range near {
			if i == 3 {
				break
			}
			if ok, err := proven(r.ID); err != nil {
				return "", err
			} else if ok {
				ref = r.ID
				break
			}
		}
	} else { // no air date to check: only a single exact name and year will do
		var exact []SearchResult
		for _, r := range near {
			if named(r) && (year == 0 || resultYear(r) == year) {
				exact = append(exact, r)
			}
		}
		if len(exact) == 1 && (year != 0 || media == "movie") {
			ref = exact[0].ID
		}
	}
	if ref == "" {
		kind := "movie"
		if media == "tv" {
			kind = "show"
		}
		msg := fmt.Sprintf("No %s on MetaDB matches '%s'", kind, name)
		if year != 0 {
			msg += fmt.Sprintf(" (%d)", year)
		}
		if media == "tv" && aired != "" {
			msg += " with an episode that aired then"
		}
		return "", &Fail{404, "not_identified", msg + ". Fix the match on your media server, or add the title on MetaDB.", ""}
	}
	found.put(cached, ref)
	return ref, nil
}
