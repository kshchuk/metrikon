---
name: resolve-identities
description: Decide who is who in a metrikon archive, that is, which mentions in documents are one person and which are namesakes. Use when the tree shows one person twice, two people fused into one, a wrong parent or spouse, somebody acting after their death, or a family with two spellings; when preparing or explaining identity cards; or when relatives tell something no document says.
---

# Resolve identities

Goal: one person in the tree is one person in life, and each join or split can be explained from documents
or from a named relative.

Two people fused into one is worse than one person shown twice: a fused person gives false parents and
children to everybody around, and is harder to notice. **In doubt, keep apart and ask.**

How sure is sure enough follows from what a mistake costs. If a false join does about ten times the damage of a
false split, join only when you would bet ten to one: above 90 %, not above 50 %. Findings that come from one
source (two copies of one decree, a name and its signature) count once.

## Order of work

1. `metrikon snapshot <file>`.
2. Get the names right first: surname cards, then person cards
   ([review-with-people](../review-with-people/SKILL.md)). If the spellings are fine, go on. Otherwise set
   `[archive] focus_surnames`,
   `[identity] given_synonyms` and the years in `metrikon.toml`: one name written in three ways is the
   usual reason for three copies of a person.
3. `metrikon identity --cards`: applies decisions, groups mentions into persons, makes the cards.
4. Look at the case in question (below). Put the evidence next to each other and give it to a person.
5. After the answers: `metrikon run`, which groups again and writes the GEDCOM file.
6. Compare the numbers `metrikon gedcom` prints before and after. A jump you cannot explain means stop.
   (`identity` prints more persons: only those with a family link go into the tree.)

If the owner cannot answer now, leave the card open and report the question with the evidence. An open
question is a good result; a guess is not.

## Evidence, strongest first

| Strong | Weak |
|---|---|
| the father's name, read the same in two documents | the same name and surname in one village |
| the birth year, within 2 or 3 years | the year of a document |
| husband or wife *and* children agree | the same house number (houses pass on to children; numbers change) |
| one act names both | a similar signature, a similar reading of the surname |

Differences that decide:

- different fathers, each named in several documents: two people;
- birth years more than 5 apart: two people;
- both stand on one sheet as separate persons: two people;
- called deceased, and later *acts* (sells, sues, testifies): namesakes, or "deceased" is misread. Look at
  both lines. Merely being *named* later is no contradiction: a tax book or a land register keeps the name
  of a dead owner for years.

## Typical false joins

- **Father and son, grandfather and grandson** with one name. The family gives names again every second
  generation. Order the documents by year and ask how old the person would be in each.
- **A child who died and the next one given the same name**, born two or three years later.
- **Brothers' sons**: cousins with the same name and surname, living at the same time. Only the father's
  name parts them.
- **A widow or a second wife** taken for the first. Look at the maiden name.
- **A name that seems unique**: with only one "Jan Nowak" known so far, the machine gives him every other Jan
  Nowak, the grandson too (`how` = `name-unique` or `dominant` in the list below).
- **A misread surname** that looks like the big family's. Look at the letters in the scan, never at how
  well it would fit.

Typical false splits: Latin, Polish, German and Ukrainian forms of a name ("Joannes", "Jan", "Johann"), a
woman under her maiden and married name, and a father's name read wrong in one document only.

## Look at the case

The review site (`metrikon serve`) and `metrikon ask "<question>"`, which needs `[cloud]`, show the documents
of a person. For a list, read the database, and only read:

```bash
sqlite3 -readonly data/archive.db "SELECT l.person_id, l.how, pm.id, pm.name, pm.role, d.id, d.year_hint
  FROM person_link l JOIN person_mention pm ON pm.id = l.mention_id
  JOIN sheet s ON s.id = pm.sheet_id JOIN document d ON d.id = s.document_id
  JOIN person p ON p.id = l.person_id WHERE p.surname = 'Nowak' ORDER BY l.person_id, d.year_hint"
```

`how` is the rule that joined the mention (`human` = a person decided). `person.id` changes with every
`identity` run: name a person to others by *mention* ids (`pm.id`), documents and years.

Every decision belongs to a person. It comes from a card and wins over any score, in later runs too. Do not
write into `identity_override`, `person` or `person_link` yourself. If no card asks the question, for example
because the two are joined already, put it into the queue and let the owner answer:

```bash
python <checkout>/skills/resolve-identities/ask_same.py 12 57 "grandfather and grandson?"
```

To take a mention out of a wrong person, ask about that mention and one *sure* mention of the person: the one
that names the father, the spouse or the house, or else the earliest in which he acts as an adult. After the
answer look at the list again: the rules may now have put the mention somewhere else.

## What the family says

Testimony has its own place, with its own source in the tree. Do not force it into documents.

```bash
metrikon known add Anna Kowal --sex f --birth "ABT 1852" --note "First wife of Jan, says his niece Maria" --reviewer "Piotr"
metrikon known link 1 spouse --mentions 12,34     # 1 IS the spouse OF the person in these mentions
metrikon known spouses --a 12,34 --b 56           # two people from documents are a couple
metrikon known list
```

- `--note` says who told it and what else they said (first wife, where they married). `--reviewer` is who
  wrote it down.
- `link` reads "ID is <rel> of the target". Check the direction with `known list`.
- **A wife added this way appears as the mother of his children** when the documents name no other mother. After
  `metrikon gedcom` look at the family. If that is not what the relative said, tell the owner, and add the
  children's mother if she is known.
- Give two or three mention ids of the person: if one disappears, the next one holds the link.
  "unresolved anchors" in `known list` means all of them are gone.
- Testimony outweighs documents in the tree. So record who said it and about what, and use it for what the
  person could know. A grandmother knows who married whom. She rarely knows a birth date from 1852.
- If testimony and a document disagree, keep both: the note says what the document says.

## Before you say "done"

- The persons in question: list of documents by year, father, spouse, children. No age above 100, no child
  before the parent was 16, no act after death.
- `metrikon gaps --root "Given Surname"`: "Check first" lists who acts after being called deceased. It does not
  notice other nonsense, such as a man who is his own grandfather. Look at parents and children yourself.
- The owner saw each join and split that changed the close family, with the reason in one sentence.
- After `metrikon persons --redo`: the mentions it lists as kept, and the decisions `metrikon identity` names as
  being about mentions that are gone, were looked at ([run-archive](../run-archive/SKILL.md)).
