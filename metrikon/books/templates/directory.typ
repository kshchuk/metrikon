// Directory: people, descendant lists, families and events, without scans.
// Data: JSON from metrikon/books/directory.py (sys.inputs "data"), built from the
// same GEDCOM as the tree in Gramps Web. One template for the book of all
// families, the book of each lineage and the book of people without a family
// link: title, subtitle and intro come with the data; labels from data.t.
// PRIVATE: the book describes real, possibly living people.
#let data = json(sys.inputs.at("data"))
#let t = data.t

#set document(title: data.title + " — " + data.subtitle)
#set text(font: ("Libertinus Serif", "DejaVu Serif"), lang: data.lang, size: 9pt)
#set par(justify: true, leading: 0.55em)
#set page(paper: "a5", margin: (inside: 1.7cm, outside: 1.2cm, top: 1.4cm, bottom: 1.5cm))
#show heading.where(level: 1): it => { pagebreak(weak: true); v(1cm); text(size: 17pt, it.body); v(0.5cm) }
#show heading.where(level: 2): it => block(above: 1em, below: 0.5em, text(size: 11pt, weight: "bold", it.body))

#let muted = rgb("#666666")
#let pg(id) = context {
  let q = query(label("p-" + id))
  if q.len() > 0 { link(label("p-" + id), str(counter(page).at(q.first().location()).first())) }
}
#let who(name, id) = if id != none [#name#super(text(fill: muted)[#pg(id)])] else [#name]
#let fmt(s, key, val) = s.replace("{" + key + "}", str(val))

// ---------- Title page ----------
#page(numbering: none)[
  #v(3.5cm)
  #align(center)[
    #text(size: 22pt)[#data.title] \
    #if data.place != "" {
      v(0.3cm)
      text(size: 12pt, data.place)
    }
    #v(0.3cm)
    #text(size: 10pt, fill: muted)[#data.subtitle]
    #v(1.5cm)
    #text(size: 9pt)[
      #fmt(fmt(fmt(fmt(t.directory_stats, "persons", data.stats.persons), "families", data.stats.families), "events", data.stats.events), "sources", data.stats.sources)
    ]
  ]
  #v(1fr)
  #align(center, text(size: 7.5pt, fill: muted, t.private_notice))
]

#set page(numbering: "1", footer: context {
  let n = counter(page).get().first()
  align(if calc.even(n) { left } else { right }, text(size: 8pt, str(n)))
})

= #t.about_book

#if data.intro != "" [#data.intro]

#t.directory_intro

*#t.how_to_read* #t.how_to_read_text

*#t.caveat* #t.caveat_text

// ---------- Family charts ----------
#if data.trees.len() > 0 [
= #t.family_trees

#t.trees_intro

// Charts keep one font size (8 pt, the natural size of the SVG). What does not
// fit the page goes on a landscape page, and only if even that is too small it
// is scaled down.
#let maxw = 12.5cm
#let maxh = 17cm
#let wide-w = 18.6cm
#let wide-h = 11.4cm
#for tr in data.trees {
  let w = tr.w * 1pt
  let h = tr.h * 1pt
  if w <= maxw and h <= maxh {
    block(breakable: false, above: 1.2em, {
      text(size: 10pt, weight: "bold", tr.title)
      v(0.15cm)
      image(tr.svg, width: w)
    })
  } else {
    page(flipped: true, margin: (x: 1cm, top: 0.9cm, bottom: 1.1cm), {
      text(size: 10pt, weight: "bold", tr.title)
      v(0.15cm)
      align(center, image(tr.svg, width: w * calc.min(1, wide-w / w, wide-h / h)))
    })
  }
}
]

// ---------- Descendant lists ----------
#if data.roots.len() > 0 [
= #t.descendant_lists

#let tree(n, g) = {
  block(above: 0.25em, below: 0.25em, pad(left: g * 0.9em, {
    text(fill: muted, size: 7.5pt)[#(g + 1). ]
    text(weight: "bold", who(n.name, n.id))
    if n.life != "" { text(size: 8pt)[ (#n.life)] }
    if n.spouses.len() > 0 { text(size: 8.5pt)[ — #n.spouses.join(", ")] }
    if n.elsewhere == true { text(size: 8pt, fill: muted)[ · #t.kids_elsewhere] }
  }))
  for k in n.kids { tree(k, g + 1) }
}

#for r in data.roots [
  == #fmt(t.descendants_of, "name", r.name)
  #tree(r, 0)
]
]

// ---------- Families ----------
#if data.families.len() > 0 [
= #t.families

#for f in data.families {
  block(breakable: false, above: 0.7em, below: 0.7em, {
    text(weight: "bold", if f.husband != none { who(f.husband, f.h_id) } else { "—" })
    if f.h_life != "" { text(size: 8pt)[ (#f.h_life)] }
    if f.wife != none {
      [ #t.at("and") ]
      text(weight: "bold", who(f.wife, f.w_id))
      if f.w_life != "" { text(size: 8pt)[ (#f.w_life)] }
    }
    if f.kids.len() > 0 {
      linebreak(); h(1em)
      text(size: 8.5pt)[#t.children: #f.kids.join("; ")]
    }
  })
}
]

// ---------- Persons ----------
= #t.persons

#for p in data.persons {
  block(breakable: true, above: 0.8em, below: 0.4em, {
    block(below: 0.35em, line(length: 100%, stroke: 0.3pt + luma(190)))
    [#text(weight: "bold", size: 10pt, p.name)#label("p-" + p.id)]
    if p.life != "" { text(size: 8.5pt)[ · #p.life] }
    set text(size: 8.5pt)
    set par(justify: false, leading: 0.45em)
    let rows = ()
    if p.parents.len() > 0 { rows.push([#t.parents: #p.parents.join("; ")]) }
    if p.spouses.len() > 0 { rows.push([#t.spouses: #p.spouses.join(", ")]) }
    if p.kids.len() > 0 { rows.push([#t.kids: #p.kids.join("; ")]) }
    if p.resi.len() > 0 { rows.push([#t.residence: #p.resi.join("; ")]) }
    if p.occu.len() > 0 { rows.push([#t.occupation: #p.occu.join(", ")]) }
    for r in rows { linebreak(); r }
    if p.events.len() > 0 {
      linebreak()
      text(style: "italic")[#t.events: ]
      p.events.map(e => (if e.date != "" { e.date + " — " } else { "" }) + e.type
        + (if e.doc != "" { " (" + e.doc + ")" } else { "" })).join("; ")
      [.]
    }
    if p.written != "" { linebreak(); text(fill: muted, size: 7.5pt)[#t.as_written: #p.written] }
  })
}

// ---------- Chronicle ----------
#if data.chronicle.len() > 0 [
= #t.chronicle

#t.chronicle_intro

#set text(size: 8.3pt)
#set par(justify: false, leading: 0.45em)
#let years = data.chronicle.map(e => e.y).dedup()
#for y in years [
  == #y
  #for e in data.chronicle.filter(e => e.y == y) [
    *#e.type*: #e.who.join(", ")#if e.doc != "" [ — #text(fill: muted)[#e.doc]] \
  ]
]
]

// ---------- Index ----------
= #t.index_persons
#set text(size: 8pt)
#columns(2)[
  #for p in data.persons [
    #p.name — #pg(p.id) \
  ]
]
