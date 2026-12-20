"""What each kind of box collects about a post."""
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    kind: str = "text"  # text | number | url | longtext


@dataclass(frozen=True)
class TypeDef:
    label: str
    fields: list[Field] = field(default_factory=list)
    group_by: list[str] = field(default_factory=list)


def _f(*specs: str) -> list[Field]:
    out = []
    for spec in specs:
        key, _, kind = spec.partition(":")
        out.append(Field(key, key.replace("_", " ").capitalize(), kind or "text"))
    return out


TYPES: dict[str, TypeDef] = {
    "places": TypeDef("Places", _f("name", "category", "address", "city", "country", "lat:number", "lon:number",
                                   "opening_hours", "website:url", "status"), ["country", "city", "status"]),
    "workouts": TypeDef("Workouts", _f("exercise", "body_part", "sets:number", "reps", "rest", "equipment", "level",
                                        "status"), ["body_part", "status"]),
    "shopping": TypeDef("Shopping", _f("product", "brand", "price:number", "currency", "shop", "link:url", "status"),
                         ["brand", "status"]),
    "furniture": TypeDef("Furniture", _f("item", "brand", "shop", "price:number", "currency", "dimensions",
                                         "material", "style", "room", "link:url", "status"), ["room", "style", "status"]),
    "tattoo_artists": TypeDef("Tattoo artists", _f("artist", "studio", "city", "country", "styles", "booking",
                                                   "price_range", "status"), ["styles", "city", "status"]),
    "resources": TypeDef("Online resources", _f("title", "kind", "url:url", "topic", "cost", "status"),
                         ["topic", "kind", "status"]),
    "films_tv": TypeDef("Films and TV", _f("title", "kind", "year", "genre", "where_to_watch", "creator", "status"),
                        ["kind", "genre", "status"]),
    "books": TypeDef("Books and articles", _f("title", "writer", "year", "kind", "topic", "link:url", "status"),
                     ["kind", "topic", "status"]),
    "games": TypeDef("Videogames", _f("title", "platform", "year", "genre", "studio", "status"),
                     ["platform", "genre", "status"]),
    "podcasts": TypeDef("Podcasts", _f("title", "episode", "host", "guest", "topic", "link:url", "status"),
                        ["topic", "status"]),
    "diy": TypeDef("DIY ideas and tutorials", _f("project", "category", "materials", "tools", "difficulty",
                                                 "time_needed", "link:url", "status"),
                   ["category", "difficulty", "status"]),
    "recipes": TypeDef("Food and recipes", _f("title", "course", "cuisine", "diet", "main_ingredients",
                                              "total_minutes:number", "time_needed", "servings",
                                              "ingredients:longtext", "steps:longtext", "link:url", "status"),
                       ["course", "cuisine", "diet", "status"]),
    "palettes": TypeDef("Colour palettes", _f("name", "colors", "mood", "use_for"), ["mood"]),
    "none": TypeDef("No type yet"),
}

RESOURCE_STATUSES = ("to try", "tried", "useful", "not useful")
WATCH_STATUSES = ("to watch", "watched", "loved", "not for me")
READ_STATUSES = ("to read", "reading", "read", "loved", "not for me")
LISTEN_STATUSES = ("to listen", "listening", "listened", "loved", "not for me")
PLAY_STATUSES = ("to play", "playing", "played", "loved", "not for me")
DIY_STATUSES = ("to try", "made it", "loved", "not for me")
PLACE_STATUSES = ("want to go", "been", "loved", "not for me", "closed")
BUY_STATUSES = ("still want", "bought", "dropped")
WORKOUT_STATUSES = ("to try", "tried", "in my routine")
TATTOO_STATUSES = ("to contact", "booked", "done")
COOK_STATUSES = ("to cook", "cooked", "loved", "not for me")
# The first word is the one-click default. An empty status means none yet; statuses are never guessed by AI.
STATUSES = {"diy": DIY_STATUSES, "resources": RESOURCE_STATUSES, "films_tv": WATCH_STATUSES, "books": READ_STATUSES, "games": PLAY_STATUSES, "podcasts": LISTEN_STATUSES,
            "places": PLACE_STATUSES, "shopping": BUY_STATUSES, "furniture": BUY_STATUSES,
            "workouts": WORKOUT_STATUSES, "tattoo_artists": TATTOO_STATUSES, "recipes": COOK_STATUSES}
