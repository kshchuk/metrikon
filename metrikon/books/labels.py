"""Labels of the books, the research plan and the Gramps Web posts, per language.

Books are written in ``[archive] target_language``. Prompts to the language
model stay in English and only ask it to write in that language; everything
the code itself prints into a book (headings, captions, role and event names,
colophons) comes from this table. English is the fallback for every key, so a
language with a partial table still produces a complete book. To add a
language, copy the ``"en"`` block and translate the values; ``{placeholders}``
must stay as they are.
"""
from __future__ import annotations

import re

from ..config import cfg

EN: dict = {
    # ---- common
    "and": "and",
    "year_unknown": "year unknown",
    "born": "b. {d}",
    "died": "d. {d}",
    "date_prefix": {"ABT": "c. ", "EST": "c. ", "BEF": "before ", "AFT": "after ",
                    "CAL": "c. "},
    "made": "Compiled on {date}.",
    "documentary_history": "a documentary history",
    "private_notice": (
        "Private edition for the family. This book describes real people, some of whom may be "
        "alive; do not publish or share it without the consent of the family."),
    "disclosure": (
        "The documents were read and translated mostly by machine. The text was drafted by a "
        "language model from the documents under a strict rule: only facts from the documents "
        "and from family testimony, historical background only as background. Where the "
        "documents are silent, the text says so. Check anything important against the scans."),
    "compiled_from": "Compiled from the documents of the archive “{archive}” and from family "
                     "testimony.",
    "tree_link": "The family tree with the scans: {url}.",
    # ---- person book
    "chapter": "Chapter {n}",
    "life_story": "Life story",
    "family": "Family",
    "family_circle": "Family circle",
    "chronology": "Chronology",
    "life_in_documents": "A life in documents",
    "documents": "Documents",
    "from_archive": "From the family archive",
    "translation": "translation",
    "translation_head": "Translation",
    "sources": "Sources",
    "family_testimony": "Family testimony",
    "stats_docs": "Based on {n} documents of the archive",
    "stats_years": ", {y0}–{y1}",
    "stats_testimony": "Based on family testimony",
    "post_title": "A documentary history: {name}",
    "post_text": "The book is attached: life story, family circle, chronology and documents "
                 "({n} documents).",
    # ---- lineage book
    "lineage_kicker": "The lineage of",
    "lineage_title": "The {surname} lineage",
    "contents": "Contents",
    "prologue": "Prologue",
    "generation": "Generation {n}",
    "other_members": "Other members of the lineage",
    "family_trees": "Family trees",
    "almost_silent": "The documents say almost nothing about this person.",
    "has_book": "A separate book about this person, with documents and a family chart, "
                "is attached to their page in the family tree.",
    "child_of": {"M": "son of {p}", "F": "daughter of {p}", "U": "child of {p}"},
    "spouse_is": {"M": "wife: {s}", "F": "husband: {s}", "U": "spouse: {s}"},
    "kids_in_tree": "children in the tree: {n}",
    "lineage_stats": "{persons} persons · {events} events",
    "lineage_post_title": "{title}: a documentary history",
    "lineage_post_text": "A documentary history of the {surname} lineage: a prologue about the "
                         "lineage and its time, then generation after generation, the life of "
                         "every person from the archive's documents, with historical background; "
                         "family trees.",
    # ---- directory (small books without scans)
    "directory_title": "{archive}",
    "directory_subtitle": "a directory: people, families and events",
    "directory_stats": "{persons} persons · {families} families · {events} events · "
                       "{sources} documents",
    "about_book": "About this book",
    "directory_intro": (
        "This is the short book of the archive: no scans of documents, only what they say about "
        "people: who was whose son or wife, when they bought and sold land, went to court, "
        "inherited, paid taxes. The full book with every sheet, its transcription and "
        "translation, and the family tree are built from the same data."),
    "how_to_read": "How to read it.",
    "how_to_read_text": (
        "In the descendant lists every generation is indented to the right; years of life are "
        "given where known. The small number next to a name is the page of the person's entry. "
        "“d. before 1905” means that a document of 1905 already calls the person deceased. "
        "Events carry the year of the document, which is not always the year of the event "
        "itself."),
    "caveat": "Caveat.",
    "caveat_text": (
        "The old manuscripts were read mostly by machine, and the genealogy was assembled from "
        "thousands of mentions. Where the documents contradict the family's knowledge, the "
        "family's knowledge wins; check anything important against the document in the full "
        "book or in the tree."),
    "trees_intro": (
        "Descendant charts of every lineage: generations run from left to right, children are "
        "stacked to the right of their parents. Blue frames are men, pink frames are women; "
        "“⚭” marks a spouse. Children of a person who married into another lineage are shown "
        "in the tree of the husband's lineage. Names and years are the same as in the lists "
        "and the entries."),
    "tree_root": "Lineage: {name}",
    "tree_part": "Descendants: {name}",
    "tree_elsewhere": "(children in another tree)",
    "tree_cont": "→ descendants in the tree “{name}”",
    "descendant_lists": "Descendant lists",
    "descendants_of": "Descendants of {name}",
    "kids_elsewhere": "children: in the list of another lineage",
    "families": "Families",
    "children": "children",
    "persons": "People",
    "parents": "Parents",
    "spouses": "Spouses",
    "kids": "Children",
    "residence": "Residence",
    "occupation": "Occupation (as in the documents)",
    "events": "Events",
    "as_written": "As written",
    "chronicle": "Chronicle",
    "chronicle_intro": "Events from the archive's documents by year (without tax receipts: "
                       "they are in the personal entries).",
    "index_persons": "Index of persons",
    "lineage_dir_title": "The {surname} lineage",
    "lineage_dir_subtitle": "people, families and events",
    "lineage_dir_intro": (
        "This book is only about the {surname} lineage: the bearers of the surname, their wives "
        "and husbands and everyone in the lineage's family trees. The book of all families of "
        "the archive and the full book of documents are built from the same data."),
    "unattached_title": "People without a family link",
    "unattached_subtitle": "neighbours, witnesses, officials and others without a family in "
                           "the tree",
    "unattached_intro": (
        "This book lists people from the archive's documents for whom no parents, spouse or "
        "children were found: neighbours, witnesses, clerks, buyers and sellers from other "
        "families. Some of them may be relatives; if you recognise someone, say so and the "
        "person can be joined to the family."),
    # ---- full album
    "album_subtitle": "documents of the archive, {y0}–{y1}",
    "album_stats": "{docs} documents · {sheets} sheets · {persons} persons in the genealogy",
    "album_intro": (
        "Every sheet takes a double page: on the left the scan, on the right the "
        "*transcription* (the text as written, line by line), the *translation* and a *note*: "
        "who from the genealogy is mentioned on the sheet and in which role, which places, and "
        "where the year comes from if the document's name does not give it."),
    "album_caveat": (
        "The old manuscripts were read mostly by machine. Lines marked ✓ were checked by a "
        "person; the rest may contain misreadings of names and numbers, and the translation "
        "inherits them. Check anything important against the scan."),
    "genealogy": "Genealogy",
    "genealogy_intro": "Families as in the family tree. Namesakes are told apart by a note in "
                       "brackets: the father's name, the birth year or the years of documents.",
    "transcription": "Transcription",
    "note": "Note",
    "father": "father {x}",
    "mentioned": "Mentioned",
    "places": "Places",
    "year_note": "year established: {how}",
    "no_scan": "no scan",
    "sheet_n": "sheet {n}",
    "sheets_n": "sheets: {n}",
    "index_places": "Index of places",
    "undated": "Undated documents",
    "decade": "{y}s",
    # ---- roles and events
    "roles": {
        "payer": "payer", "owner": "owner", "seller": "seller", "buyer": "buyer",
        "party": "party", "plaintiff": "plaintiff", "defendant": "defendant",
        "witness": "witness", "neighbour": "neighbour", "heir": "heir",
        "deceased": "deceased", "guardian": "guardian", "ward": "ward",
        "addressee": "addressee", "sender": "sender", "official": "official",
        "notary": "notary", "priest": "priest", "child": "child", "parent": "parent",
        "spouse": "spouse", "godparent": "godparent", "other": "mentioned"},
    "event_types": {"Birth": "Birth", "Death": "Death"},
    # ---- research plan (gaps.py)
    "plan_title": "Archive research plan",
    "plan_intro": ("Generated from the archive's documents (`metrikon gaps`). Distance is the "
                   "number of family links from {root}. Year ranges are derived from the "
                   "documents; check inventory and file numbers in the archives' finding aids."),
    "check_first": "Check first: contradictions",
    "plan_persons": "Persons",
    "distance": "distance {n}",
    "k_known": "known",
    "k_written": "as written",
    "k_search": "search",
    "known_birth": "b. {d}",
    "known_death": "d. {d}",
    "known_marriage": "married {d}",
    "known_active": "active in documents {a}–{b}",
    "known_dead_by": "called deceased in {y}",
    "known_house": "house no. {h}",
    "known_docs": "{n} documents",
    "range_unknown": "range unknown",
    "range_contradictory": "range contradictory (see “Check first”)",
    "todo_birth": "birth date: baptism registers{place}, {rng} — {where}",
    "todo_death": "death date: death and burial registers{place}, {rng} — {where}",
    "todo_marriage": "marriage: marriage registers{place}{before} — {where}",
    "todo_property": "house no. {houses} → plot: {where}",
    "before_year": ", before {y}",
    "no_archive": "no archive configured for this — add [[gaps.archives]] to metrikon.toml",
    "conflict": ("**{name}** — called deceased in {dead}, but acts in person in a document "
                 "of {acts}: a namesake or a matching error?"),
    "task_kinds": {"birth": "birth date", "death": "death date", "marriage": "marriage",
                   "property": "plot in the cadastre"},
    # ---- Gramps Web extras (gramps_extras.py)
    "task_conflicts_title": "Check first: contradictions in dates",
    "task_conflicts_text": "People are called deceased earlier than they act in documents — a "
                           "namesake or a matching error:",
    "task_title": "Search: {name} — {what}",
    "task_known": "Known: {known}.",
    "task_written": "As written: {names}.",
    "task_distance": "Distance from {root}: {n}.",
    "blog_about_title": "About the archive “{archive}”",
    "blog_about_text": (
        "This tree is built from the papers of the archive “{archive}”. It holds {persons} "
        "persons, {families} families and {events} events from {sources} documents. Every "
        "person has sources: the scan of the sheet, the line that names them and a machine "
        "translation of the document.\n\nThe old manuscripts were read mostly by machine; the "
        "genealogy was assembled from thousands of mentions and from the family's knowledge. "
        "Where documents contradict the family's knowledge, the family's knowledge wins."),
    "blog_howto_title": "How to read this tree",
    "blog_howto_text": (
        "• Namesakes are told apart by a note in brackets: the father's name, the birth year or "
        "the years of documents.\n"
        "• Events come from documents: purchase, sale, inheritance, lawsuit, witness, "
        "guardianship, tax payments. The date of an event is the year of the document.\n"
        "• “Died before 1905” means that a document of 1905 calls the person deceased.\n"
        "• Every source has the scan of the sheet and the translation in a note; every citation "
        "has the cropped line that names the person.\n"
        "• The “Tasks” tab is the archive research plan: where to look for dates of birth, "
        "death and marriage."),
    "blog_time_title": "The family through time",
    "blog_time_roots": "Founders in the descendant lists: {roots}.",
    "blog_time_period": "{period}: {n} events — {kinds}. Most often in the documents: {people}.",
    "blog_time_more": "The full chronicle by year is in the directory book.",
    "post_file": "The file is attached to this post.",
    "post_directory_title": "Directory: all families of the archive",
    "post_directory_text": (
        "A small book for reading and printing (A5): family trees, descendant lists, families, "
        "personal entries with events, a chronicle by year and an index of persons. No scans."),
    "post_lineage_dir_title": "Directory of the lineage: {surname}",
    "post_lineage_dir_text": "{intro}\n\nIn the book: {n} persons, trees, descendant lists, "
                             "families, personal entries and a chronicle.",
    "post_unattached_title": "Directory: people without a family link",
    "post_album_title": "The full book of the archive (all documents)",
    "post_album_text": (
        "The whole archive: every sheet on a double page — the scan on the left, the "
        "transcription (as written) and the translation on the right, a note on the people "
        "mentioned; indexes of persons and places. Large — better downloaded over Wi-Fi. Lines "
        "marked ✓ were checked by a person."),
}

UK: dict = {
    "and": "та",
    "year_unknown": "рік невідомий",
    "born": "нар. {d}",
    "died": "пом. {d}",
    "date_prefix": {"ABT": "бл. ", "EST": "бл. ", "BEF": "до ", "AFT": "після ", "CAL": "бл. "},
    "made": "Зібрано {date}.",
    "documentary_history": "документальна історія",
    "private_notice": (
        "Приватне видання для родини. Книга описує реальних людей, деякі з них можуть бути "
        "живими; не публікуйте й не поширюйте її без згоди родини."),
    "disclosure": (
        "Документи прочитано й перекладено переважно машиною. Текст написано мовною моделлю за "
        "документами за суворим правилом: лише факти з документів і родинних свідчень, "
        "історичне тло — лише як тло. Де документи мовчать, текст про це каже. Важливе "
        "перевіряйте за сканами."),
    "compiled_from": "Зібрано з документів архіву «{archive}» і зі свідчень родини.",
    "tree_link": "Родинне дерево зі сканами: {url}.",
    "chapter": "Розділ {n}",
    "life_story": "Життєпис",
    "family": "Родина",
    "family_circle": "Родинне коло",
    "chronology": "Хронологія",
    "life_in_documents": "Життя в документах",
    "documents": "Документи",
    "from_archive": "З архіву родини",
    "translation": "переклад",
    "translation_head": "Переклад",
    "sources": "Джерела",
    "family_testimony": "Свідчення родини",
    "stats_docs": "За {n} документами архіву",
    "stats_years": ", {y0}–{y1}",
    "stats_testimony": "За свідченнями родини",
    "post_title": "Документальна історія: {name}",
    "post_text": "Книга — у вкладенні: життєпис, родинне коло, хронологія й документи "
                 "({n} док.).",
    "lineage_kicker": "Рід",
    "lineage_title": "Рід {surname}",
    "contents": "Зміст",
    "prologue": "Пролог",
    "generation": "Покоління {n}",
    "other_members": "Інші члени роду",
    "family_trees": "Родинні дерева",
    "almost_silent": "Документи майже мовчать про цю людину.",
    "has_book": "Окрема книга про цю людину — з документами й родинною схемою — на її "
                "сторінці в родинному дереві.",
    "child_of": {"M": "син: {p}", "F": "донька: {p}", "U": "дитина: {p}"},
    "spouse_is": {"M": "дружина: {s}", "F": "чоловік: {s}", "U": "подружжя: {s}"},
    "kids_in_tree": "дітей у дереві: {n}",
    "lineage_stats": "{persons} осіб · {events} подій",
    "lineage_post_title": "{title}: документальна історія",
    "lineage_post_text": "Документальна історія роду {surname}: пролог про рід і його час, далі "
                         "покоління за поколіннями — життєпис кожної людини за документами "
                         "архіву, з історичним тлом; родинні дерева.",
    "directory_title": "{archive}",
    "directory_subtitle": "довідник: люди, родини й події",
    "directory_stats": "{persons} осіб · {families} родин · {events} подій · "
                       "{sources} документів",
    "about_book": "Про цю книгу",
    "directory_intro": (
        "Це скорочена книга архіву: тут немає сканів документів, лише те, що з них відомо про "
        "людей, — хто чий син і чия дружина, коли купували й продавали землю, судилися, "
        "отримували спадщину, платили податки. Повна книга з кожним аркушем, транскрипцією й "
        "перекладом і родинне дерево побудовані з тих самих даних."),
    "how_to_read": "Як читати.",
    "how_to_read_text": (
        "У родовідних розписах кожне покоління зсунуте вправо; поруч — роки життя, якщо "
        "відомі. Маленьке число біля імені — сторінка особової статті. «Пом. до 1905» означає, "
        "що в документі 1905 року людину вже названо покійною. Події мають рік документа, а не "
        "завжди рік самої події."),
    "caveat": "Застереження.",
    "caveat_text": (
        "Старі рукописи читала переважно машина, і родовід зведено з тисяч згадок. Де документи "
        "суперечать знанню родини, перевага — за знанням родини; важливе перевіряйте за "
        "документом у повній книзі чи в дереві."),
    "trees_intro": (
        "Схеми нащадків кожного роду: покоління йдуть зліва направо, діти — стовпчиком праворуч "
        "від батьків. Блакитні рамки — чоловіки, рожеві — жінки; «⚭» — подружжя. Хто перейшов "
        "в інший рід через шлюб, того дітей показано в дереві роду чоловіка. Імена й роки — ті "
        "самі, що в розписах і особових статтях."),
    "tree_root": "Рід: {name}",
    "tree_part": "Нащадки: {name}",
    "tree_elsewhere": "(діти — в іншому дереві)",
    "tree_cont": "→ нащадки — в дереві «{name}»",
    "descendant_lists": "Родовідні розписи",
    "descendants_of": "Нащадки: {name}",
    "kids_elsewhere": "діти — у розписі іншого роду",
    "families": "Родини",
    "children": "діти",
    "persons": "Особи",
    "parents": "Батьки",
    "spouses": "Подружжя",
    "kids": "Діти",
    "residence": "Проживання",
    "occupation": "Заняття (як у документах)",
    "events": "Події",
    "as_written": "Як записано",
    "chronicle": "Хроніка",
    "chronicle_intro": "Події з документів архіву за роками (без податкових квитанцій — вони в "
                       "особових статтях).",
    "index_persons": "Покажчик осіб",
    "lineage_dir_title": "Рід {surname}",
    "lineage_dir_subtitle": "люди, родини й події",
    "lineage_dir_intro": (
        "Ця книга — лише про рід {surname}: носії прізвища, їхні дружини й чоловіки та всі, "
        "хто є в родинних деревах роду. Спільну книгу всіх родин архіву і повну книгу "
        "документів зібрано з тих самих даних."),
    "unattached_title": "Люди без прив'язки",
    "unattached_subtitle": "сусіди, свідки, урядники й інші — без родини в дереві",
    "unattached_intro": (
        "У цій книзі — люди з документів архіву, для яких не знайдено ні батьків, ні подружжя, "
        "ні дітей: сусіди по ділянках, свідки, писарі, покупці й продавці з інших родин. Хтось "
        "із них, можливо, родич — якщо впізнаєте, скажіть, і людину буде приєднано до родини."),
    "album_subtitle": "документи архіву, {y0}–{y1}",
    "album_stats": "{docs} документів · {sheets} аркушів · {persons} осіб у родоводі",
    "album_intro": (
        "Кожен аркуш займає розворот: ліворуч — скан, праворуч — *транскрипція* (текст так, як "
        "написано, рядок за рядком), *переклад* і *примітка*: хто з родоводу згаданий на "
        "аркуші і в якій ролі, які місця, звідки відомий рік, якщо його немає в назві "
        "документа."),
    "album_caveat": (
        "Старі рукописи читала переважно машина. Рядки, позначені ✓, перевірила людина; решта "
        "може містити помилки читання імен і чисел, а переклад — успадковувати їх. "
        "Перевіряйте важливе за сканом."),
    "genealogy": "Родовід",
    "genealogy_intro": "Родини — так само, як у родинному дереві. У дужках — ім'я батька і рік "
                       "народження або роки документів, якщо в родині є тезки.",
    "transcription": "Транскрипція",
    "note": "Примітка",
    "father": "батько {x}",
    "mentioned": "Згадані",
    "places": "Місця",
    "year_note": "рік встановлено: {how}",
    "no_scan": "скана немає",
    "sheet_n": "аркуш {n}",
    "sheets_n": "аркушів: {n}",
    "index_places": "Покажчик місць",
    "undated": "Документи без дати",
    "decade": "{y}-ті",
    "roles": {
        "payer": "платник", "owner": "власник", "seller": "продавець", "buyer": "покупець",
        "party": "сторона", "plaintiff": "позивач", "defendant": "відповідач",
        "witness": "свідок", "neighbour": "сусід", "heir": "спадкоємець",
        "deceased": "покійний", "guardian": "опікун", "ward": "підопічний",
        "addressee": "адресат", "sender": "відправник", "official": "урядник",
        "notary": "нотаріус", "priest": "священик", "child": "дитина",
        "parent": "батько/мати", "spouse": "подружжя", "godparent": "хрещений",
        "other": "згадано"},
    # Event types as metrikon.gedcom writes them -> book labels.
    "event_types": {
        "Birth": "Народження", "Death": "Смерть", "Purchase": "Купівля", "Sale": "Продаж",
        "Inheritance": "Спадщина", "Lawsuit (plaintiff)": "Судова справа (позивач)",
        "Lawsuit (defendant)": "Судова справа (відповідач)", "Witness": "Свідок",
        "Guardian": "Опікун", "Ward": "Підопічний", "Letter": "Лист",
        "Neighbouring plot": "Сусідня ділянка", "Contract": "Контракт",
        "Lawsuit": "Судова справа", "Court decree": "Ухвала суду",
        "Land register": "Земельна книга", "Certificate": "Свідоцтво",
        "Military record": "Військовий документ", "Notice": "Повідомлення",
        "Tax payments": "Сплата податків"},
    "plan_title": "План архівного пошуку",
    "plan_intro": ("Згенеровано з документів архіву (`metrikon gaps`). Відстань — кроки "
                   "родинних зв'язків від {root}. Діапазони років виведено з документів; номери "
                   "описів і справ уточнюйте в путівниках архівів."),
    "check_first": "Спершу перевірити — суперечності",
    "plan_persons": "Особи",
    "distance": "відстань {n}",
    "k_known": "відомо",
    "k_written": "як записано",
    "k_search": "шукати",
    "known_birth": "нар. {d}",
    "known_death": "пом. {d}",
    "known_marriage": "шлюб {d}",
    "known_active": "діє в документах {a}–{b}",
    "known_dead_by": "названо померлим у {y}",
    "known_house": "буд. № {h}",
    "known_docs": "{n} док.",
    "range_unknown": "діапазон невідомий",
    "range_contradictory": "діапазон суперечливий — див. «Спершу перевірити»",
    "todo_birth": "дата народження: метрики хрещень{place}, {rng} — {where}",
    "todo_death": "дата смерті: метрики смертей{place}, {rng} — {where}",
    "todo_marriage": "шлюб: метрики шлюбів{place}{before} — {where}",
    "todo_property": "будинок № {houses} → ділянка: {where}",
    "before_year": ", до {y}",
    "no_archive": "архів для цього не задано — додайте [[gaps.archives]] у metrikon.toml",
    "conflict": ("**{name}** — названо померлим у {dead}, але діє сам у документі {acts}: "
                 "тезко чи помилка зіставлення?"),
    "task_kinds": {"birth": "дата народження", "death": "дата смерті", "marriage": "шлюб",
                   "property": "ділянка в кадастрі"},
    "task_conflicts_title": "Спершу перевірити: суперечності в датах",
    "task_conflicts_text": "Людей названо померлими раніше, ніж вони діють у документах — "
                           "тезка чи помилка зіставлення:",
    "task_title": "Пошук: {name} — {what}",
    "task_known": "Відомо: {known}.",
    "task_written": "Як записано: {names}.",
    "task_distance": "Відстань від {root}: {n}.",
    "blog_about_title": "Про архів «{archive}»",
    "blog_about_text": (
        "Це дерево побудовано з паперів архіву «{archive}». У ньому {persons} осіб, "
        "{families} родин і {events} подій із {sources} документів. Кожна особа має джерела: "
        "скан аркуша, рядок, де її названо, і машинний переклад документа.\n\nСтарі рукописи "
        "читала переважно машина; родовід зведено з тисяч згадок і зі знань родини. Де "
        "документи суперечать знанню родини, перевага — за знанням родини."),
    "blog_howto_title": "Як читати це дерево",
    "blog_howto_text": (
        "• Тезки розрізняються приміткою в дужках: ім'я батька, рік народження або роки "
        "документів.\n"
        "• Події — з документів: купівля, продаж, спадщина, судова справа, свідок, опіка, "
        "сплата податків. Дата події — рік документа.\n"
        "• «Помер до 1905» означає, що в документі 1905 року людину названо покійною.\n"
        "• У кожного джерела — скан аркуша й переклад у примітці; у цитати — вирізаний рядок, "
        "де людину названо.\n"
        "• Вкладка «Задачі» — план архівного пошуку: де шукати дати народження, смерті й "
        "шлюбу."),
    "blog_time_title": "Родина в часі",
    "blog_time_roots": "Родоначальники в розписах: {roots}.",
    "blog_time_period": "{period}: {n} подій — {kinds}. Найчастіше в документах: {people}.",
    "blog_time_more": "Повна хроніка за роками — у довіднику.",
    "post_file": "Файл — у вкладенні цього запису.",
    "post_directory_title": "Довідник: усі родини архіву",
    "post_directory_text": (
        "Мала книга для читання й друку (A5): родинні дерева-схеми, родовідні розписи, родини, "
        "особові статті з подіями, хроніка за роками, покажчик осіб. Без сканів документів."),
    "post_lineage_dir_title": "Довідник роду: {surname}",
    "post_lineage_dir_text": "{intro}\n\nУ книзі: {n} осіб, дерева-схеми, розписи, родини, "
                             "особові статті й хроніка.",
    "post_unattached_title": "Довідник: люди без прив'язки",
    "post_album_title": "Повна книга архіву (усі документи)",
    "post_album_text": (
        "Весь архів: кожен аркуш розворотом — ліворуч скан, праворуч транскрипція (як "
        "написано) і переклад, примітка про згаданих людей; покажчики осіб і місць. Велика — "
        "краще завантажувати через Wi-Fi. Рядки, позначені ✓, перевірила людина."),
}

TABLES = {"en": EN, "uk": UK}


def language() -> str:
    """The language books are written in: [archive] target_language."""
    return str(cfg("archive", "target_language", "en") or "en").split("-")[0].lower()


def table(lang: str | None = None) -> dict:
    """All labels for ``lang`` with English filling the gaps (nested dicts merged)."""
    lang = lang or language()
    out = {k: (dict(v) if isinstance(v, dict) else v) for k, v in EN.items()}
    for k, v in TABLES.get(lang, {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k].update(v)
        else:
            out[k] = v
    return out


def role(t: dict, r: str) -> str:
    return t["roles"].get(r, r)


def event_type(t: dict, kind: str) -> str:
    return t["event_types"].get(kind, kind)


_MON = {m: i for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG",
                                     "SEP", "OCT", "NOV", "DEC"], 1)}


def date(d: str | None, t: dict) -> str | None:
    """A GEDCOM date for a book: 'ABT 1850' -> 'c. 1850', '9 JUN 1844' -> '9.06.1844',
    'FROM 1901 TO 1910' -> '1901–1910'."""
    if not d:
        return None
    m = re.match(r"FROM (\d+) TO (\d+)", d)
    if m:
        return f"{m.group(1)}–{m.group(2)}"
    head = d.split()[0]
    pre = t["date_prefix"].get(head, "")
    if head in t["date_prefix"]:
        d = d.split(" ", 1)[1] if " " in d else ""
    m = re.match(r"(?:(\d{1,2}) )?([A-Z]{3}) (\d{3,4})", d)
    if m and m.group(2) in _MON:
        day = f"{int(m.group(1))}." if m.group(1) else ""
        return f"{pre}{day}{_MON[m.group(2)]:02d}.{m.group(3)}"
    return pre + d
