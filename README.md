# Job Hunter

Finds jobs that match you, tailors your resume to each one **without inventing anything**,
checks it the way an ATS would, and tracks every application in a spreadsheet.
**You press Submit**: nothing is ever sent for you.

```
jobhunt run   →  search Indeed/LinkedIn/Dice + company career pages  →  drop bad fits  →  Claude scores each job 0-100
              →  tailors your resume for the best ones  →  ATS keyword check  →  Job Tracker.xlsx
jobhunt apply 12  →  opens the job page + your tailored resume  →  you submit  →  marked "applied" with today's date
```

## Set up (once)

```bash
cd ~/code/job-hunter
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
jobhunt init                       # creates ~/JobHunt/config.yaml
open -e ~/JobHunt/config.yaml      # what to search for, where, what matters to you
jobhunt resume ~/Downloads/My-Resume.docx
open -e ~/JobHunt/resume/resume.json   # check every line: tailoring only uses this
```

Needs Claude Code (`claude`) signed in. Scoring and tailoring cost about $0.02-0.05 per job.

## The board

```bash
jobhunt ui        # opens http://127.0.0.1:8790 (this Mac only)
```

It opens on **Today**, then **My board** and **Explore**.

### Today (what to do now, in order)

1. **Follow up**: applications with no answer 5 working days after you applied. *Write
   email* opens a short draft in your mail app (when the posting gave a recruiter email;
   otherwise *Copy a note*); you edit and send it. Then *I followed up* (next check in 5
   working days), *They replied*, or *Wait 3 days*. After two follow-ups it offers *Close it*.
2. **Apply now**: jobs that meet your ATS rule, newest postings first.
3. **Almost there**: within 10 points of your minimum, with what's missing: keywords already
   on your resume (a re-tailor fixes those) and ones that aren't (add only if true).
4. **Good fits, not tailored yet**, and **New in Explore** since yesterday.
5. **What's working**: applications, answers, answer rate and interviews per source.

**This week's plan**: once a week, Today asks for a few lines: how many applications and
messages you'll send, which days and at what time you'll search, and the first thing you'll
do (it starts from last week's plan; *Not this week* stops asking until Monday). Then the card
shows plan against actual: applications (the day you mark a job applied), people messaged
(the messages you log) and interviews, with a mark for where you'd be if you spread the
plan over your days, and past weeks' plans against what happened. Why: in a [randomized
trial](https://www.aeaweb.org/articles?id=10.1257/app.20170566) (Abel et al., 2019, young
job seekers in South Africa), writing down when to search and how many applications to
send raised applications by about 15% and led to more offers. Kept in
`~/JobHunt/plan.json`, readable only by you.

**Morning run**: *Run it now*, or *Turn on…* to have your Mac do it every weekday at a
time you pick (from the terminal: `jobhunt schedule on --at 07:30`). It refreshes Explore,
runs your saved searches, scores and tailors the best new jobs (about the same Claude usage
as *Find jobs*), then shows a notification such as "3 ready to apply, 1 follow-up due". It
never applies to anything. If the Mac is asleep then, it runs when it wakes. Log:
`~/JobHunt/daily.log`. Turn it off with `jobhunt schedule off`.

Items under **Apply now** show the same warning flags as Explore (Reposted, Old, Possibly
evergreen) when the job is also in Explore.

**Alerts between runs**: set filters in Explore, click **Save search for alerts** and give
it a name; then turn alerts on in Settings, Morning run (or `jobhunt alerts on`). Every 2
hours on weekdays, 8am to 8pm by default (you pick the hours), your Mac does a light check:
it reads only the company career pages you watch (no job boards, no looking for new
companies, no AI) and runs each saved search over the listings that came in since its last
check. New matches show a notification such as "3 new matches: Stripe, Notion...". With
[terminal-notifier](https://github.com/julienXX/terminal-notifier) installed (`brew install
terminal-notifier`) and the board running, clicking it opens Explore with that search;
otherwise the notification gives the link. The check and the morning run share a lock, so
a check that comes during the morning run skips its turn. Saved searches are kept in
`~/JobHunt/alerts.json`; the log is `~/JobHunt/alerts.log`.

### My board

Your jobs as cards in pipeline columns: **To review → Ready → Applied → Replied →
Interviewing → Offer** (and Closed). Drag a card to change its status. Click one for the details:

- **Fit** (how well it suits your experience) and **ATS match** against your minimum
- **Keyword chips**: green = in the tailored resume, orange = on your resume but not in this
  tailored version (re-tailor), red = missing. **+ I have this** adds a skill you really have
  to your master resume (shown and removable under *My resume*)
- **Tailor / Re-tailor**, **Apply…** (opens the posting and shows your resume in Finder;
  you submit, then confirm), recruiter contact, notes, the tailored resume and the posting
- **+ Add job**: paste a Dice, LinkedIn or careers-page link (or the description)
- **Send to Job Hunter** (in the + Add job window): drag it to your bookmarks bar.
  - On a **LinkedIn search results page** (or a LinkedIn alert email open in Gmail, or a Dice
    search) it sends every job listed, about 25 per page; click again on the next page for
    more. Your rules (remote, contract, titles) are checked before any scoring, jobs already
    on the board are skipped, and pages are read one at a time (about a minute per 25). If
    LinkedIn says "too many requests", it stops and tells you; send the page again later.
  - On **one job's page** (LinkedIn, ZipRecruiter, Indeed, a company site) it sends that job.
  - Nothing is added until you press *Add and score*.
- **LinkedIn job alerts**: copy the alert email and paste it into the description box of
  + Add job; its job links are picked out and added the same way
- **Find jobs**: runs the search in the background with live progress

### Explore (many listings, you filter)

Click **Explore** at the top. **Refresh listings** pulls listings for your search terms from
Himalayas, Jobicy, Remote OK, Remotive, Dice, Indeed, the internship and new-grad lists
(below) and company career pages (a few
minutes, no AI, kept in `~/JobHunt/explore.db` for 21 days). Untick **Indeed** to skip it;
tick **Include LinkedIn (slower, may be rate-limited)** to add LinkedIn to that one refresh
(see Limits). When Indeed gives the company's own apply link, it becomes the job's apply
link, and if it points at a hiring system that company's career page is watched too. Everything found is kept: no filter is on until
you pick one, and search, filters and sorting run on this Mac's database, 50 listings at a
time, so it stays quick with tens of thousands of listings.

- **Search** (title, company, location and the full text) updates as you type.
- **Filters**, each with how many listings it would show: location and open to US;
  workplace (remote, hybrid, on-site); job type (contract, full-time, C2C, W2,
  contract-to-hire, internship, new grad); internship term (Summer 2027...); experience (junior, mid, senior, lead, from the title or "N+ years");
  posted within; pay listed; software roles; hide your excluded titles/companies; hide jobs
  on your board; hide staffing agencies; hide likely ghost jobs; hide jobs that won't
  sponsor a visa; says it sponsors visas; source; company (the busiest ones are one click away); companies to hide.
  **Filters** shows how many are on, **Clear all** turns them off, and your picks are
  remembered in this browser.
- **Sort**: *Best match for you* (when you have a resume), *Newest* or *Pay*. The match %
  on each card is plain word matching, no AI: the share of your resume's skills the listing
  mentions and how many words of its title are in your own titles and skills. It is worked
  out when a listing is saved and again when your resume changes.

- **Agency** marks a listing from a staffing agency or IT consulting firm: posted on CATS
  (a system staffing agencies use), a company name that says staffing or consulting, text
  such as "our client" or "on behalf of a client", recruiter text (several of C2C/W2, visa
  status and an hourly rate), or a company on your known-agencies list. Hover the badge to
  see which. The list is `~/JobHunt/agencies.txt`, made the first time from about 100
  well-known US IT staffing firms; add or remove names freely (one per line) and the next
  refresh uses it. Contract seekers often want agency jobs, so **Hide staffing agencies**
  is off until you turn it on.
- **Likely ghost job** flags, plain rules and no AI: **Reposted** (the same company and
  title came back after being gone at least 7 days with a new link or date, or it is on
  more than one of the company's own boards), **Old** (posted, or open in Explore, more
  than 45 days) and **Possibly evergreen** (titles like "Talent Pool" or "General
  Application"). **Hide likely ghost jobs** hides all three. A flag is a hint, not proof:
  some real jobs are reposted.

- **Visa** chips say what the posting itself says, with its words when you hover:
  **No sponsorship** ("unable to sponsor", "without sponsorship", "No H1B/OPT"), **US
  citizens only** (including "USC/GC only"), **Clearance** (a security clearance, which needs
  US citizenship) and **Mentions sponsorship** ("visa sponsorship is available"; a "no" in
  the same posting wins). **Hide jobs that won't sponsor a visa** hides the first three.
  It reads only the posting: one that says nothing gets no chip, a posting without its text
  (some Workday and Paylocity lists) can't be checked until its text is read, and the
  application form may still ask. A chip is a reason to look, not a verdict. Today shows the
  first three on jobs you have added.

- **Internship & new-grad lists**: the lists students already use, which SimplifyJobs keeps
  on GitHub (about 5,000 internships and 3,000 new-grad jobs, each linking to the
  employer's own posting). Each refresh reads them on this Mac and keeps only the facts
  (company, title, places, date posted, terms, the link); nothing from them is put in this
  repository. Pick the source, **Internship** or **New grad** under job type, or a term
  such as **Summer 2027**. The lists' sponsorship field is almost always "unknown", so only
  their "does not offer sponsorship" and "U.S. citizenship required" are used (they feed
  **Hide jobs that won't sponsor a visa**). Links to hiring systems in them
  (Greenhouse, Lever, Workday...) are new career pages to watch, up to 60 a refresh, like
  any link Explore finds. **New grad** also marks titles such as "New Grad",
  "Entry-level", "Early Career" and "Graduate Program" from every source.

- **Widen my search** (under the search box, and in Settings → Search): job titles next to
  the ones you search. Searching only the titles you already know misses jobs: in a
  [randomized trial](https://docs.iza.org/dp10068.pdf) (Belot, Kircher and Muller, 2019),
  job seekers shown related occupations searched more broadly and got more interviews.
  Pick one of your search terms or type any title. Job Hunter reads it as one of O*NET's
  occupations (the Labor Department's free occupation database; click another if it
  guessed wrong) and lists the occupations O*NET rates most related, each with the titles
  people in it use and how many Explore listings have each title. **Search in Explore**
  puts `title:"Data Scientist"` in the search box (those words, together, in the title;
  you can type that too); **+ Add to my searches** adds the title to your search terms for
  the next run. A suggestion is a title to look at, not a promise you're qualified. The
  first time, it downloads four O*NET files (about 7 MB) from onetcenter.org to
  `~/JobHunt/onet/`; nothing about you is sent.

Tick jobs and **Add selected** (or **Add** on one): only then is each job read in full and
scored by Claude, and it appears on your board.

Adzuna is optional: **Add Adzuna key…** saves your App ID and Key on this Mac only
(`~/JobHunt/adzuna.json`, never shown again). It is used only when you tick *Use Adzuna this
time*: one call per search term, and never past the call limit you set (the free trial has
25 calls in total).

#### Career pages

Many companies post every opening on a hiring system with a free public job list. Explore
reads those lists directly, from eight systems: Greenhouse, Lever, Ashby, Workable,
SmartRecruiters, Paylocity, CATS (used by staffing agencies) and Workday. It never logs in
anywhere, never fills in or sends an application, and asks politely: at most 8 requests at
a time (one at a time for Workable), saying who it is (`JobHunter/1.0 (personal job
search)`), with timeouts. A request that timed out, failed on the server (HTTP 5xx) or got
"too many requests" (HTTP 429) is asked again after a pause (3 s, then 9 s); a site that
keeps saying 429 is left alone until the next run. A 404 is never asked again (it means not
found), and a 429 never counts as "not found".

**How companies are found** (all by themselves):

- **Links**: any listing, or job on your board, whose posting or apply link points at one
  of the eight systems (`boards.greenhouse.io/acme/...`, `recruiting.paylocity.com/...`,
  `devselect.catsone.com/careers/25605/...`, `acme.wd5.myworkdayjobs.com/Careers/...`)
  adds that company, once its job list loads and the company's name matches.
- **Names**: up to 60 company names a refresh, from Explore and your board, are tried under
  likely board names (`acmedata`, `acme-data`, without Inc/LLC/Corp or words like Labs) on
  the five systems that use plain names, 8 at a time. A guess counts only if it is that
  company: Greenhouse, Workable and SmartRecruiters must give the same name; Lever and
  Ashby give none, so one of their postings must mention it. Paylocity, CATS and Workday
  ids can't be guessed: they come from links only.
- **Common Crawl**: `jobhunt companies seed` (or **Find more** on the board, and once a
  week in the morning run) asks Common Crawl's public index which addresses on each
  system it has seen, takes the company id from each, and checks a few hundred new ones
  a run (each refresh checks 200 more while any wait). `jobhunt companies verify --all`
  checks the whole queue now, 200 at a time with the same limits, saying how far it is;
  stop it any time and run it again to carry on.
  If Common Crawl's index server is down, the same index is read from its public file
  server instead (small byte-range reads of the index files). Lever doesn't let crawlers
  in, so Common Crawl has no Lever companies.
- **A list you download**: `jobhunt companies import <file or folder>` reads every link in
  it, in any format, and queues the job boards on the eight systems above, checked the same
  way (200 now by default, `--check N`; the rest on later refreshes). For example the
  employer registry of [career-ops](https://github.com/career-ops-hq/career-ops) (its
  `employers/boards` folder; "Employer registry by the career-ops contributors, CC BY 4.0").
  Rows it marks retired are skipped. Only the company ids are kept, in `explore.db`.

**Any other careers site** (`jobhunt companies add https://careers.acme.com`, or **Add
career page link**): if the page has no link to one of the eight systems, Job Hunter reads
the site the way search engines' job listings do. It reads robots.txt first and follows
its Disallow rules (the rules for `jobhunter`, else for `*`), then the sitemaps it names
(or `/sitemap.xml`), and keeps the addresses that look like job pages (`/jobs/...`,
`/careers/...`, `/positions/...`). A page counts only if it has a schema.org `JobPosting`
record. The site is added only if a few of its newest job pages have one. It is then read
once a day, with every refresh and morning run: at most 200 new job pages a site a day, two
requests at a time. Pages already read aren't read again, and a 403 or "too many requests"
stops that site until the next day. These show up as "careers site" (`sitemap:careers.acme.com`).

A lookup that finds nothing is remembered for 30 days.

**What's read**: every active company's whole job list on each refresh and each morning run,
config companies first, then the ones not checked for longest. Reading stops starting new
companies after 10 minutes (`jobhunt companies check --minutes N`); the rest go first next
time. A company whose list fails three runs in a row (an error or 404) becomes inactive.
Every job is kept; Paylocity and SmartRecruiters jobs come without their text, which is
read when you add the job. When the same job is on a job board and on the company's own
page, the company's posting is kept.

**Workday** is slow (seconds per request) and its list gives only the title, "N Locations"
and "Posted 3 Days Ago", so it is asked carefully: it searches on Workday's side for the
topic words of your search terms (one search each, up to 3, e.g. `python`), uses the site's
own Remote Type or contract filters when you set remote only or contract only and the site
has them, and stops at 200 matching jobs a company, half a second between requests. New
jobs whose title your skip-words keep get their detail page (the text, full or part time,
locations with the country, the posting date), at most 40 a company a run; the first "too
many requests" ends that for the run, and the rest come next time. One job posted in several
places is one listing (its Workday job id, e.g. JR2031271).

**On the board**: **Companies (N)** under Sources opens the list (search it; each shows its
system, last check and jobs found). **Add career page link** takes any job-board link, the
company's own careers page (it finds the board link on it) or a name. **Remove** stops
reading one, and nothing adds it back by itself. Two companies can share a name (a Workable
"Notion" may not be the Notion you know): if one looks wrong, remove it.

**In the terminal**: `jobhunt companies list`, `add <link or name>`, `remove <link or
portal:id>`, `seed [--crawls 2 --pages 2 --check 200]`, `check [--minutes 10]`,
`import <file or folder> [--check 200]`, `verify [--all | --check 200]`.

Company ids in config.yaml look like `greenhouse:gitlab`, `paylocity:{guid}`,
`cats:{sub}/{portal id}` and `workday:{tenant}/wd5/{site}`, all taken from a real link.

### Apply helper (Chrome, Edge, Brave, Arc)

A toolbar button that fills a job application form for you: name, email, phone, LinkedIn,
your saved answers (work authorization, sponsorship, rate, notice…) and the tailored resume
for that job, attached as "Your Name Resume.docx". It never presses Submit, never answers
demographic (EEO) questions, outlines what it filled in blue and required questions it left
for you in orange, and refuses jobs below your ATS rule. After you submit, its *mark Applied*
button records the date on your board.

**Workday** applications (`myworkdayjobs.com`, `myworkdaysite.com`) are filled step by
step. You pick *Apply Manually* (or *Autofill with Resume*) and sign in or create the
Workday account yourself; Job Hunter never touches passwords. Then click the Job Hunter
button once, and every step is filled as it appears:
- **My Information**: name, address, phone, and Workday's own dropdowns such as State
  ("GA" from your answers becomes "Georgia") and the country phone code.
- **My Experience**: the tailored resume. If a resume is already uploaded, it isn't added
  again; the panel asks you to check that it's the tailored one.
- **Application Questions**: work authorization, sponsorship, rate and the rest of your
  saved answers.

Questions it has no answer for (phone type, "How did you hear about us?", "Have you worked
here before?") are outlined orange for you. Voluntary Disclosures and Self Identify
(demographic, veteran and disability questions, and the signature) are never filled, nor
is anything on Review. It never clicks Next, Save and Continue or Submit: you check each
step and click them yourself. A Workday application page is matched to the job on your
board by its address (the posting's link plus `/apply/...`).

Set up once: board → **Apply helper** → *Show the extension folder*; in Chrome open
`chrome://extensions`, turn on Developer mode, *Load unpacked* that folder, and pin the button.
Fill in your answers in the same window. Then: **Apply…** on a job → the site's Apply button →
the Job Hunter button. Keep `jobhunt ui` running while you apply. Safari can't run it.
(After updating Job Hunter, click the reload arrow on the extension in `chrome://extensions`.)

It listens on 127.0.0.1 only, and its API needs a key that only the page it serves knows.

## Settings (on the board)

Board → **Settings** changes `~/JobHunt/config.yaml` for you, so you don't have to edit it by hand:

| Tab | What |
| --- | --- |
| Search | Search terms, remote only, contract only, titles and companies to skip, how recent (`hours_old`), job sites (Indeed, LinkedIn, Dice, Glassdoor) |
| Apply rules | Minimum ATS match to apply, required keywords only, minimum fit to tailor, longest resume, and resume tailoring: **Honest** (tailors the best fits by itself) or **Off** (only the jobs you pick). There is no other mode and nothing is approved or sent for you |
| Morning run | The weekday schedule, and alerts between runs (on/off, hours, saved searches) |
| Connections | Claude, Gmail, Adzuna (below) |
| Answers | The Apply helper's saved answers |

Every save is checked the same way `jobhunt` checks the file at startup before it's written;
the previous file is kept as `config.yaml.bak`, your comments stay, and settings the page
doesn't know are refused. Everything else (locations, companies, about_me, model…)
is still edited in the file.

## Connections

Board → **Settings** → *Connections* shows what is connected and how to connect the rest.
Everything runs on this Mac; passwords and keys live only in `~/JobHunt` (readable only by
you), never in this repository.

### Claude (Desktop or Code)

`jobhunt mcp` is a small MCP server that lets Claude use your board: "what should I do
today?", "search Explore for remote Django contracts and add the best two", "tailor #37",
"I had an interview with Atash, mark it". Claude starts it on this Mac over stdio; nothing
listens on the network.

```bash
jobhunt mcp --install     # adds "jobhunt" to Claude Desktop (backs up its settings first,
                          # keeps your other servers) and prints the Claude Code command:
claude mcp add --transport stdio --scope user --env JOBHUNT_HOME=... jobhunt -- <python> -m jobhunt.cli mcp
```

Quit and reopen Claude Desktop afterwards. Its tools: `today`, `list_jobs`, `show_job`,
`search_explore`, `add_listing`, `add_job`, `tailor`, `mark`, `followed_up`, `stats`.
There is **no apply or submit tool**: Claude can record that you applied (your
`min_ats_to_apply` rule still holds), but applying is done by you, in your browser.
Tailoring through Claude follows the same honesty rules as everywhere else.

### LinkedIn connections (a file you download)

Explore cards and Today show who you know at each company ("You know 2 here", with names
and positions on hover), and Explore gets the filter **I know someone there**. Referred
applicants get interviews far more often than cold applications, so it's worth asking
before you apply.

Job Hunter never logs in to LinkedIn or looks anyone up. You download your own data: on
LinkedIn, Settings, Data privacy, *Get a copy of your data*, pick **Connections**; LinkedIn
emails a link. Open the .zip and pick `Connections.csv` in Settings, Connections (or run
`jobhunt contacts import ~/Downloads/Connections.csv`; the .zip works there too). It is
kept only on this Mac (`~/JobHunt/contacts.db`, readable only by you) and never sent to
Claude (a Claude-written message sees one person's position, never their name). *Forget contacts* removes it.

Matching is by the company each person listed when you downloaded the file, compared the
way discovery compares names ("Acme Data, Inc." = "AcmeData", "Palantir Technologies" =
"Palantir"). People change jobs, so check before you ask. Several outlets report (LinkedIn
hasn't confirmed) that downloads requested from 20 December 2026 may leave out company and
position: download yours before then. A later file without companies still loads and keeps
the companies you imported before.

**Messages to people you know.** A job's details show **People you know here** (or type
someone else's name). **Message…** asks how you know them and for one sentence in your own
words, then **Write a draft** (plain, no AI) or **Draft with Claude** (about 100 words from
your resume and the posting only: no invented experience or shared history, your sentence
kept word for word; Claude sees the person's position and what you typed, never their
name). The first message asks for advice or a 15-minute chat, not a referral. You edit it,
**Copy** it into LinkedIn or your mail app and send it yourself; Job Hunter never sends
anything or guesses email addresses. Click **I sent it** to log it (in `contacts.db`; *Forget
contacts* keeps this log). If they haven't replied a week later, Today's **Nudge once**
offers one short follow-up; after that it stops reminding you. *They replied* and *Stop*
end it.

### H-1B records (government files you download)

For international students: each job's details get an **H-1B record** from the government's
own data, and Explore gets the filter **Filed H-1Bs (gov data)** with a chip on each card
("H-1B: 41 LCAs, 22 new approved").

- **Labor Department LCA files** ([disclosure data](https://www.dol.gov/agencies/eta/foreign-labor/performance),
  `LCA_Disclosure_Data_FY2026_Q1.xlsx` to `Q4`): certified H-1B Labor Condition
  Applications, the wage filing made before a petition. The panel shows the latest year's
  count, wage levels I to IV (I and II usually mean entry level; since March 2026 the
  lottery gives Level I one entry and Level IV four), the median offered wage, new hires
  and transfers, filings for titles like this job's and in its state, and the titles filed
  most.
- **USCIS H-1B Employer Data Hub** ([CSV per fiscal year](https://www.uscis.gov/tools/reports-and-studies/h-1b-employer-data-hub)):
  approvals and denials. *New employment* includes F-1 (OPT) to H-1B changes of status;
  newer files also have *change of employer* (transfers).
- **Possibly cap-exempt** (no lottery) when the employer looks like a university, hospital
  or research institute, or files as an educational institution. There is no official list.

The Labor Department's site refuses automated downloads, so download the files in your
browser, leave them in Downloads and click **Import** in Settings → Connections (or run
`jobhunt h1b import`, or give the files). They're kept in `~/JobHunt/h1b.db`; importing a
file again replaces it. Employers are matched by name: the same name, the name without words
like Technologies, and for one-word names their other legal names (Amazon: AMAZON.COM
SERVICES, AMAZON WEB SERVICES; never META SOFT for Meta). The panel lists the names it
matched. It's research help, not a verdict: an LCA isn't an approval, counts include
renewals and transfers, and none of it says whether a team sponsors new graduates.

### OPT clock (F-1 students)

In Settings → OPT, enter your EAD's start and end dates, tick **STEM OPT extension** if you
are on it, and add each job with its dates. Today then shows the clock: days without work
used against the limit (90 on post-completion OPT, 150 in total with the STEM extension),
the day you'd reach it if you stay without work, and a reminder to report a new job, or the
end of one, within 10 days (*I reported it* clears it). A day counts as employed only for
work of at least 20 hours a week related to your degree. It counts by the published rules
([Study in the States](https://studyinthestates.dhs.gov/sevis-help-hub/student-records/fm-student-employment/f-1-optional-practical-training-opt),
[USCIS](https://www.uscis.gov/working-in-the-united-states/students-and-exchange-visitors/optional-practical-training-extension-for-stem-students-stem-opt));
your school's DSO has the final word.

With STEM OPT on, each job's details get **E-Verify** (STEM OPT employers must be enrolled):
**Check E-Verify** copies the company name and opens E-Verify's public employer search;
record what you found (*It's enrolled* / *Not found*). Job Hunter never looks employers up
itself. Kept in `~/JobHunt/opt.json`, readable only by you.

### Gmail (read-only job sync)

Settings → *Connections* → Gmail: your address and a Google **app password**
(myaccount.google.com/apppasswords; needs 2-Step Verification; it isn't your Google
password). It's kept in `~/JobHunt/mail.json` (readable only by you), never shown again,
and *Forget* deletes it.

- It reads your inbox over IMAP (SSL) with the mailbox opened **read-only** (EXAMINE) and
  only searches and reads (`BODY.PEEK`, so nothing is even marked read). It never sends,
  moves, flags or deletes mail.
- The first check covers the last 14 days, then only new mail: with every morning run and
  when you click *Check now*.
- Emails are picked **without AI** first: from a hiring system (Greenhouse, Lever, Ashby,
  Workable, SmartRecruiters, Dice, LinkedIn), from a company or recruiter on your board, or
  with a subject like "application", "interview" or "unfortunately". Only those go to
  Claude, which says what each is (confirmation, reply, interview, rejection, job alert,
  unrelated) and which job it's about.
- **Nothing changes by itself.** Today shows *Suggested updates* ("#37 Atash: looks like an
  interview request (Dec 8)") with Accept and Dismiss. Accept updates the job the same way
  the board does, so reply and interview dates and your stats stay right.
- Job links in LinkedIn, Dice and Indeed alert emails go into Explore (source *Job alert
  emails*); ones your title/company rules exclude are marked, and the *Hide my excluded
  titles/companies* filter hides them.
- `~/JobHunt/mail.db` keeps only each job email's message id, date, sender, subject and the
  suggestion. Email text is read for the moment and never stored.

### Job boards (Dice, LinkedIn, Indeed) in your own browser

The Apply helper extension works with the sites you're already signed into. It never stores
site passwords or cookies and never signs in for you.

- **Dice Easy Apply**: click Easy Apply, then the Job Hunter button. It fills the step on
  screen (contact details, your answers, the tailored resume) and fills each next step as it
  appears. You click Next, Review and Submit; it never does.
- **LinkedIn Easy Apply is off by default.** LinkedIn's help center says it doesn't allow
  browser extensions that automate its site and that it can restrict accounts that use
  them. On LinkedIn the button says so and fills nothing. Apply on the company's own site
  instead (look the company up in Explore): the helper fills those, and they get more
  replies. To fill Easy Apply anyway, tick *Also fill LinkedIn Easy Apply* in Settings →
  Answers (saved in `~/JobHunt/helper.json`).
- **Save a hiring post**: on LinkedIn anywhere but job pages (your feed, someone's activity,
  a post's own page), click the Job Hunter button. On a post's own page it offers **Save
  this post**; in the feed it asks you to click the post you want, and that click is caught
  so it doesn't open, like or follow anything (Esc cancels). Only that one post is read from
  your screen: who posted it, their headline, its text, its links and its age. It never
  scrolls, searches or expands "…more" for you (click "…more" yourself and save again to
  keep the whole text). Posts go to the board's **Posts** view (`~/JobHunt/posts.db`), which
  reads the roles, company, place, visa wording, links and any email the post gives, with
  plain rules (no AI, so check them against the post), and shows who you know there. **Add
  to board** reads the post's job link if it has one (a hiring system or careers page; never
  a LinkedIn short link or a form), else uses the post's text, and scores it like any job.
  You can also paste a post you saw elsewhere (your phone, Slack, Discord).
- **Send this search to Explore**: on a Dice, LinkedIn or Indeed results page (one of your
  saved searches), click the Job Hunter button. The jobs listed there go into Explore
  (source *Your saved searches*) without AI; ones your title/company rules exclude are
  marked (a filter on the page). For more,
  go to the next page and click again.

## Every day (terminal)

| Command | What it does |
| --- | --- |
| `jobhunt ui` | The board (above) |
| `jobhunt run` | Find new jobs, score them, tailor resumes for the best (`min_fit_to_tailor`) |
| `jobhunt add <link>` | Add a job you found on Dice, LinkedIn or a careers page. If the page can't be read, copy the description and add `--clipboard` |
| `jobhunt list` | Best matches first |
| `jobhunt show 12` | Fit reasons, watch-outs, missing keywords, ATS score, recruiter contact |
| `jobhunt apply 12` | Opens the job and your tailored resume; you submit; it records the date. Refused below `min_ats_to_apply` |
| `jobhunt mark 12 interviewing --note "Call Tue 3pm"` | Statuses: applied, replied, interviewing, offer, rejected, not_interested, closed |
| `jobhunt daily` | The morning run once (`--explore-only` skips the searches and uses no AI) |
| `jobhunt schedule on --at 07:30` | Run it every weekday by itself (`off`, or no word for its status) |
| `jobhunt contacts import <file>` | Your LinkedIn Connections.csv (or its .zip); `contacts` alone shows the count, `contacts forget` removes them |
| `jobhunt h1b import [files]` | Import the DOL LCA .xlsx and USCIS Data Hub .csv files (default: the ones in ~/Downloads); `h1b` alone shows what's imported, `h1b show <company> [--title ...]` prints its record |
| `jobhunt alerts` | The light check once (`--notify` shows notifications); `alerts on --start 8 --end 20`, `off`, `status` |
| `jobhunt note 12 "Referred by Priya"` | Add a note |
| `jobhunt tailor 12` | Tailor for one specific job (even a low-scoring one) |
| `jobhunt sheet` | Open the spreadsheet |
| `jobhunt mcp --install` | Connect Claude Desktop / Claude Code to your board (see Connections) |

## Settings worth knowing (`~/JobHunt/config.yaml`)

| Setting | What it does |
| --- | --- |
| `remote_only: true` | Keep only clearly remote jobs (anything saying hybrid/on-site is dropped) |
| `job_type: contract` | Keep only contracts (C2C, W2 contract, 1099, contract-to-hire) |
| `min_ats_to_apply: 97` | Nothing can be marked applied (board or terminal) below this ATS match |
| `sites: [indeed, linkedin, dice]` | Where `jobhunt run` searches (also `glassdoor`; ZipRecruiter blocks automated searches, so use the Send to Job Hunter button there). Indeed, Glassdoor and Dice filter age, remote and contract themselves. LinkedIn is searched without logging in and gets one filter only (age); remote, contract, US and age are checked again here. It runs at most 8 searches (search term × location), 50 results each, 3–6 seconds apart, and stops for the run when it says "too many requests" |
| `companies: [greenhouse:gitlab, lever:acme, workday:acme/wd5/Careers]` | Company career pages checked on every search (and always read first by Explore), through the hiring systems' free public job feeds: greenhouse, lever, ashby, workable, smartrecruiters, paylocity, cats, workday. The id is the one in the company's job-board link (see Career pages) |
| `company_keywords: [python]` | Only career-page jobs mentioning one of these are scored (default: the specific words in your search terms) |
| `max_tailor_per_run: 0` | Score only; tailor the ones you pick |
| `resume_mode: off` | Never tailor by itself (`honest`, the default, tailors the best fits). No other value is accepted |

## Files (all in `~/JobHunt`, readable only by you)

| File | What |
| --- | --- |
| `config.yaml` | Your search settings (`config.yaml.bak`: the one before the last Settings save) |
| `resume/resume.json` | Your master resume as facts. The only source tailoring may use |
| `tailored/<id>-<company>-<title>.docx` | The resume for that job (and a `.txt` for paste-in forms) |
| `Job Tracker.xlsx` | The spreadsheet. Rebuilt on every change, so edit status and notes with `jobhunt mark` / `note`, not in the sheet |
| `jobs.db` | The data behind the spreadsheet |
| `mail.json` | Your Gmail address and app password (only if you connect Gmail) |
| `mail.db` | Job emails seen: id, date, sender, subject and the suggestion. No email text |
| `explore.db` | Explore's listings, watched companies and the history behind the Reposted flag |
| `agencies.txt` | Your known staffing agencies (edit freely) |
| `alerts.json` | Your saved searches for alerts and the alerts schedule |
| `contacts.db` | Your LinkedIn connections, if you imported them (name, profile link, company, position), and the log of messages you sent |
| `posts.db` | Hiring posts you saved (the post's text, author, headline, links) |
| `opt.json` | Your OPT dates, jobs on OPT and E-Verify answers (Settings → OPT) |
| `h1b.db` | The DOL LCA and USCIS H-1B files you imported (public government data) |
| `plan.json` | Your weekly plans (Today, This week's plan) |
| `onet/` | O*NET's occupation files for Widen my search (public data, downloaded once) |

## How it stays honest

- Tailoring gets your master resume and the job, and may only reorder, trim and reword.
- Code then **copies** employers, titles, dates, schools and contact details from your master,
  **removes** any skill you don't list, and **flags** any number or job keyword that wasn't in
  your master (shown by `jobhunt tailor` and in the ATS notes). Read those before sending.
- Recruiter name, email and phone come **only from the job posting**. Anything not literally
  in the posting is thrown away. Nothing is looked up elsewhere.
- Claude runs with no tools at all: it can't read your files, browse, or send anything.

## The ATS score

Share of the job's keywords your tailored resume contains (required ones count 3× preferred),
minus 5 per format problem (no email/phone, missing sections, too short or long). Common
equivalents count (BS = Bachelor's degree, Postgres = PostgreSQL). Real ATS systems vary;
use it to spot gaps, not as a promise. A low score with an honest resume is fine: the
"Missing" list tells you what to learn or what to mention if you really have it. Tips cost
nothing: for example, job dates written in more than one style ("Jan 2023" and "2022"),
which some parsers misread as years of experience.

## Limits

- LinkedIn is the least reliable source, on purpose. Job Hunter never logs in to it (no
  password, no cookies), so it sees only LinkedIn's public job search: it often answers
  "too many requests" (HTTP 429) after a few searches, and then LinkedIn is skipped until
  the next run (no retrying in a loop). It takes one filter at a time, so it is asked for
  recent jobs and the remote/contract/US checks happen here, which means fewer of its 50
  results per search are kept. Results come one page at a time with pauses, so a LinkedIn
  search takes minutes. For more of LinkedIn, run a search in your own browser and use
  **Send this search to Explore**, or add jobs by link.
- Postings re-shared by job boards (e.g. "Tech Ladies") show the board as the company.
- No auto-submit, on purpose: it gets accounts banned and sends weak applications.

## Credits

Widen my search uses information from the
[O*NET 31.0 Database](https://www.onetcenter.org/database.html) by the U.S. Department of
Labor, Employment and Training Administration (USDOL/ETA), used under the
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) license. Job Hunter matches titles
to occupations and counts listings with it; USDOL/ETA has not approved, endorsed or tested
these changes. O*NET® is a trademark of USDOL/ETA.

## Develop

```bash
.venv/bin/python -m pytest -q && .venv/bin/ruff check src tests
```

The Workday autofill also has a browser test: a made-up Workday-style page in headless
Google Chrome, served from this Mac only. Run it with
`JOBHUNT_BROWSER_TESTS=1 .venv/bin/python -m pytest -q tests/test_extension.py`.
