---
name: plan-archive-research
description: Plan which records to look for next, where, and how to ask an archive for them. Use when the tree has gaps (missing births, deaths, marriages, parents, plots), when asked "what should we look for next" or "where could this be kept", when setting up [gaps] archives, when searching finding aids, or when writing a request to an archive and recording what came back.
---

# Plan archive research

Goal: a short list of records worth asking for, each with the reason, the years, the place where it should
be, and how sure that is. And letters an archivist can answer without guessing.

**Never invent a signature.** A fond, inventory, file or page number comes from a finding aid, a catalogue
page or a document you can name. If you have not seen it, write "fond unknown" and say where to look. A wrong
number costs the owner weeks and a fee.

## Order of work

1. **Tell metrikon where to look.** In `metrikon.toml`, one entry per group of records:

   ```toml
   [gaps]
   root = "Jan Nowak 1875"          # Given Surname [birth year]
   [[gaps.archives]]
   name = "Regional state archive, parish registers of Example Village"
   covers = ["birth", "death", "marriage"]      # birth, death, marriage, property, any
   years = "1784-1939"
   note = "online up to 1900"
   ```

   Only holdings you checked. The note goes into the plan, so put the source and the access there.
2. `metrikon gaps`: the plan is `data/export/research-plan.md`.
3. **Contradictions first.** The section "Check first" is usually a wrong join or a misread word, not a gap.
   Solve it with [resolve-identities](../resolve-identities/SKILL.md). Otherwise you look for a person who never
   lived.
4. **Look at home.** Unread sheets, backs of documents, unanswered cards: `metrikon status`,
   `metrikon ask "<question>"`. A receipt in the drawer may hold the date.
5. **Choose** (below), then search finding aids, then write.
6. **Record the answer**, also a negative one.

## Which record first

Score each by what it opens, not by how easy it is:

1. one that decides a contradiction, or separates two namesakes;
2. one that names the parents of the *earliest* known person: it opens a generation;
3. a marriage: it names two families, often the parents, ages and villages;
4. a birth or a death that only completes a date: last.

Before a request goes on the list, name two possible answers and what you would do after each. If both lead to
the same next step, the record is not worth asking for now. Among the rest, take first what gives most for its
cost: (chance that the record exists and is found) x (how much of the tree the answer decides) against fee and
waiting time. Rough grades are enough; the order matters, not the number.

Narrow the years before you ask. `gaps` derives them with wide rules (an adult is at least 18, a parent at least
16 years older than the child, nobody over 100). Use the documents to cut further: first child, first
signature, "widow of" in a tax book, a house passed on. Ten years are a fair request, sixty are not.

Where no register survived, go round: duplicates of the registers sent to the bishop or the court, registers of
the neighbouring parish or of another confession, family sheets, recruitment lists, land registers and
cadastre (house number, heirs), notaries' files, inheritance cases, school lists, tax books.

## Finding the place

- First which parish, district and court the village belonged to *in that year*. Borders and names moved, and
  several villages share a name. Write district and region with the name, and the old forms.
- Then fond, inventory, file, from the archive's own guide or catalogue. Note the address of the page and the
  day you read it.
- Say how sure each step is: **seen** (the catalogue lists this village and these years), **likely** (the
  neighbouring villages are there), **guess**. Only *seen* goes into `[[gaps.archives]]` as a fact.
- The index of a film or a surname search gives candidates. The image decides.

## The request

One letter, one archive, at most three questions. In the language of the archive. In it:

1. who asks, and the relation to the person if the law asks for it. The owner fills in personal data;
2. the record: kind, village with district, confession or authority, years from and to;
3. the person: name in all spellings found, parents, spouse, house number, what is known and from what;
4. the signature, *only if seen*, with the place where you saw it. Otherwise: "please tell us in which fond";
5. what is wanted: to know whether it exists, a scan, a certified copy. Ask for the price first;
6. how to answer.

Leave out the story of the family and other living people. Draft it, and let the owner read and send it.

## Recording what came back

- Scans: `metrikon add`, with the signature in the folder or file name. Then
  [run-archive](../run-archive/SKILL.md). A record typed from a letter is not a scan: keep the letter too.
- "Not found": write into the notes of the project (`docs/knowledge.md`) what was searched, by whom, in which
  years, on what day, and correct `years` or `note` of the archive. Then nobody pays for it twice.
- Run `metrikon gaps` again. `metrikon gramps-extras` turns the plan into private research tasks in Gramps Web.

## Before you say "done"

- Every item has: person, record, years, place, certainty, reason. No number without a source.
- At most five items are marked "now". The rest waits.
- The plan stays private: it names living people too.
