# Glossary

What the words in these docs mean. One word, one meaning: where another
repository uses the same word, its entry says how the two meanings relate.

## Business

A **business** is one company the engine works for. It is the same thing
everywhere the word appears, in this repository and in the screens that
read it:

- **Here: one control repository.** A business is a copy of this repository
  with its own `business.yml` (its name under `business:`), `policy.yml`,
  `schedules/` and the rest of its own files
  ([new-business.md](new-business.md)). Each business has its own GitHub
  organisation and App, its own model accounts, its own kill switch and its
  own tracker; nothing is shared between two businesses.
- **In the session store: one company.** A business is one tenant of the
  session store, and the tenant's `slug` is the broker's name for the
  business ([sessions.md](sessions.md#data-model)). Screens show it as a
  company; "company" and "business" name the same thing.
- **In BRODEC: the same companies, one model, not two.** BRODEC's
  architecture docs settled it: the owner's businesses are the session
  store's companies. BRODEC's own `businesses` records (a name, GitHub
  organisations and repositories, machines, a colour) only group his
  machines' jobs under those companies; they are a label and a view, grant
  nothing, and are made to match a company by its name.
- **In the lab: a business lane is that business's room.** The lab's
  *business lane* is where one business's unattended work runs (its
  runners, its broker connections, its memory). It belongs to exactly one
  business; it is not a business of its own.
- **In bromigOS: the manifest describes one business.** A
  `bromigos business` manifest holds one business's settings once and
  renders this repository's `business.yml` from them
  ([tickets.md](tickets.md)). It describes a business; it does not make a
  second kind.

So the status feed has one feed per business
([status-feed.md](status-feed.md)), the lead and VECTOR's desk run per
business, and "every company gets what the first one has" means every
business ([new-business.md](new-business.md#every-company-gets-what-the-first-one-has)).

Not a business: a repository the agents work in (a business has many,
listed in `projects.yml`), a GitHub organisation (a business may work in
more than one), and a product the business makes.
