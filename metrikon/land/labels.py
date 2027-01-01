"""Labels of the land page, the tables and the Gramps places, per language.

They extend the labels of the books (``books.labels``): ``table()`` gives both
in one dictionary, and English fills the gaps of every other language. To add
a language, copy ``EN`` and translate the values; ``{placeholders}`` stay.

Words for how well a place is known are chosen with care: a relative must not
read a guess as a fact.
"""
from __future__ import annotations

from ..books import labels as books

EN: dict = {
    "lang": "en",
    "decimal": ".",
    "land_title": "Land of the family",
    "area_units": {"ha": "ha", "a": "ares", "m²": "m²"},
    "land_private_notice": (
        "Private page for the family. It tells about real people, some of whom may be alive; "
        "do not publish or share it without the consent of the family."),
    "topo_map": "Topographic map",
    "certainty": {
        "exact": "exact place",
        "likely": "likely place",
        "field": "only the field is known",
        "unknown": "place not known",
    },
    "kinds": {
        "sale": "Sale", "gift": "Gift", "inheritance": "Inheritance", "dowry": "Dowry",
        "exchange": "Exchange", "lease": "Lease", "division": "Division",
        "register": "Entry in the land register", "court": "Court case",
        "mortgage": "Mortgage", "building": "Building", "demolition": "Demolition",
        "other": "Other event",
    },
    # "Where it was", one sentence after another.
    "place": {
        "exact": "The exact place is known.",
        "exact_drawn": "It is marked on the map with a solid line.",
        "likely": "The likely place is known, but it is not certain.",
        "likely_drawn": "It is marked on the map with a dashed line.",
        "likely_radius": "The plot was probably somewhere inside the dashed circle, up to {m} m"
                         " from its middle.",
        "not_drawn": "Nobody has marked it on the map yet.",
        "field": "The papers name only the field: {area}.",
        "field_drawn": "They do not say where in it the plot was, so the map shows the name of"
                       " the field and no plot.",
        "field_unnamed": "The papers name only a field, and where that field was is not known."
                         " So the plot is not on the map.",
        "unknown": "Where this plot was is not known, so it is not on the map.",
    },
    "no_date": "No date",
    "map_off": "Where it was checked, this map is off by up to {m} m.",
    "map_unmeasured": "How well this map fits the modern one has not been measured.",
    "facts": {
        "parcels": "Parcels", "register": "Land register", "community": "Cadastral commune",
        "area": "Field", "size": "Size", "what": "What", "price": "Price",
        "neighbours": "Neighbours", "documents": "Document",
    },
    # Words the page itself uses.
    "page": {
        "search": "Search",
        "search_hint": "Name, parcel number or year",
        "found": "Found: {n}",
        "nothing": "Nothing found. Try a surname, a parcel number or a year.",
        "no_area": "Field not named",
        "parcel_no": "No.",
        "back": "All plots",
        "signs": "How well the place is known",
        "where": "Where it was",
        "show": "Show on the map",
        "steps": "Step by step",
        "from": "From",
        "to": "To",
        "compared": "A person compared this with the scan.",
        "not_compared": "Not yet compared with the scan.",
        "doubts": "Still doubtful",
        "people": "People",
        "area_text": "The map shows only the name of this field, not its borders.",
        "area_plots": "Plots of the family here",
        "area_empty": "No plot of the family is linked to this field.",
        "map": "Map",
        "maps": "Maps",
        "background": "Modern map",
        "old": "Old map over the modern one",
        "old_none": "No old map",
        "opacity": "How strongly the old map shows",
        "compare": "Two maps side by side",
        "compare_start": "Compare two maps",
        "compare_stop": "Stop comparing",
        "compare_hint": "Drag the white line on the map.",
        "compare_line": "Line between the two maps",
        "left": "Left",
        "right": "Right",
        "bigger": "Bigger map",
        "smaller": "Smaller map",
        "zoom_in": "Zoom in",
        "zoom_out": "Zoom out",
        "offline": "The modern map did not load. It needs the internet.",
        "sheet_missing": "The picture of the old map is missing. Keep the folder “maps” next to"
                         " this page.",
    },
    "noscript": "This page needs JavaScript. Please open it in an ordinary web browser.",
    "yes": "yes",
    "no": "no",
    "columns": {
        "id": "Id", "title": "Plot", "area": "Field", "parcels": "Parcels",
        "register": "Land register", "community": "Cadastral commune",
        "certainty": "How well the place is known", "size": "Size as written",
        "size_ha": "Size, ha", "date": "Date", "year": "Year", "kind": "Event", "from": "From",
        "to": "To", "what": "What", "step_size": "Size in the document",
        "step_size_ha": "Size in the document, ha", "price": "Price",
        "neighbours": "Neighbours", "documents": "Document",
        "checked": "Compared with the scan", "doubts": "Still doubtful", "note": "Note",
        "plot_note": "Note on the plot",
    },
}

UK: dict = {
    "lang": "uk",
    "decimal": ",",
    "land_title": "Земля родини",
    "area_units": {"ha": "га", "a": "сот.", "m²": "м²"},
    "land_private_notice": (
        "Приватна сторінка для родини. Вона розповідає про реальних людей, дехто з них може "
        "бути живий; не публікуйте її й не передавайте далі без згоди родини."),
    "topo_map": "Топографічна карта",
    "certainty": {
        "exact": "точне місце",
        "likely": "ймовірне місце",
        "field": "відоме лише урочище",
        "unknown": "місце невідоме",
    },
    "kinds": {
        "sale": "Продаж", "gift": "Дарування", "inheritance": "Спадщина", "dowry": "Посаг",
        "exchange": "Обмін", "lease": "Оренда", "division": "Поділ",
        "register": "Запис у земельній книзі", "court": "Судова справа",
        "mortgage": "Застава", "building": "Будівництво", "demolition": "Знесення",
        "other": "Інша подія",
    },
    "place": {
        "exact": "Точне місце відоме.",
        "exact_drawn": "На карті його позначено суцільною лінією.",
        "likely": "Відоме ймовірне місце, але певності немає.",
        "likely_drawn": "На карті його позначено пунктиром.",
        "likely_radius": "Ділянка була, мабуть, десь усередині пунктирного кола, не далі ніж"
                         " {m} м від його середини.",
        "not_drawn": "На карті його ще ніхто не позначив.",
        "field": "Папери називають лише урочище: {area}.",
        "field_drawn": "Де саме в ньому була ділянка, вони не кажуть, тому на карті є назва"
                       " урочища, а ділянки немає.",
        "field_unnamed": "Папери називають лише урочище, а де воно було, невідомо. Тому на"
                         " карті ділянки немає.",
        "unknown": "Де була ця ділянка, невідомо, тому на карті її немає.",
    },
    "no_date": "Без дати",
    "map_off": "Там, де це перевірили, карта зміщена не більше ніж на {m} м.",
    "map_unmeasured": "Наскільки точно ця карта лягає на сучасну, не виміряно.",
    "facts": {
        "parcels": "Парцели", "register": "Земельна книга", "community": "Кадастрова громада",
        "area": "Урочище", "size": "Площа", "what": "Що саме", "price": "Ціна",
        "neighbours": "Сусіди", "documents": "Документ",
    },
    "page": {
        "search": "Пошук",
        "search_hint": "Ім'я, номер парцели або рік",
        "found": "Знайдено: {n}",
        "nothing": "Нічого не знайдено. Спробуйте прізвище, номер парцели або рік.",
        "no_area": "Урочище не назване",
        "parcel_no": "№",
        "back": "Усі ділянки",
        "signs": "Наскільки відоме місце",
        "where": "Де це було",
        "show": "Показати на карті",
        "steps": "Крок за кроком",
        "from": "Від кого",
        "to": "Кому",
        "compared": "Людина звірила це зі сканом.",
        "not_compared": "Зі сканом ще не звірено.",
        "doubts": "Досі під сумнівом",
        "people": "Люди",
        "area_text": "На карті є лише назва цього урочища, а не його межі.",
        "area_plots": "Ділянки родини тут",
        "area_empty": "З цим урочищем не пов'язано жодної ділянки родини.",
        "map": "Карта",
        "maps": "Карти",
        "background": "Сучасна карта",
        "old": "Стара карта поверх сучасної",
        "old_none": "Без старої карти",
        "opacity": "Наскільки видно стару карту",
        "compare": "Дві карти поруч",
        "compare_start": "Порівняти дві карти",
        "compare_stop": "Закінчити порівняння",
        "compare_hint": "Тягніть білу лінію на карті.",
        "compare_line": "Лінія між двома картами",
        "left": "Ліворуч",
        "right": "Праворуч",
        "bigger": "Більша карта",
        "smaller": "Менша карта",
        "zoom_in": "Збільшити",
        "zoom_out": "Зменшити",
        "offline": "Сучасна карта не завантажилася. Для неї потрібен інтернет.",
        "sheet_missing": "Немає зображення старої карти. Тримайте папку «maps» поруч із цією"
                         " сторінкою.",
    },
    "noscript": "Для цієї сторінки потрібен JavaScript. Відкрийте її у звичайному браузері.",
    "yes": "так",
    "no": "ні",
    "columns": {
        "id": "Id", "title": "Ділянка", "area": "Урочище", "parcels": "Парцели",
        "register": "Земельна книга", "community": "Кадастрова громада",
        "certainty": "Наскільки відоме місце", "size": "Площа, як написано",
        "size_ha": "Площа, га", "date": "Дата", "year": "Рік", "kind": "Подія",
        "from": "Від кого", "to": "Кому", "what": "Що саме", "step_size": "Площа в документі",
        "step_size_ha": "Площа в документі, га", "price": "Ціна", "neighbours": "Сусіди",
        "documents": "Документ", "checked": "Звірено зі сканом", "doubts": "Досі під сумнівом",
        "note": "Примітка", "plot_note": "Примітка до ділянки",
    },
}

TABLES = {"en": EN, "uk": UK}


def table(lang: str | None = None) -> dict:
    """Labels of the books and of the land page in ``lang``, or in the language of the books."""
    lang = (lang or books.language()).split("-")[0].lower()
    return _merged(books.table(lang), EN, TABLES.get(lang, {}))


def _merged(*tables: dict) -> dict:
    """Later tables win; a group of labels keeps the words the later table does not have."""
    out: dict = {}
    for t in tables:
        for k, v in t.items():
            out[k] = {**out.get(k, {}), **v} if isinstance(v, dict) else v
    return out
