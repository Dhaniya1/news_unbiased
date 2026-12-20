<div align="center">
  <img src="./news_unbiased_logo.png" alt="News Unbiased" width="140" />
  <h1>News Unbiased</h1>
  <p>Read the news without the spin — compare coverage across publishers, check claims, explore timelines, and listen to daily briefings.</p>
  <p>
    <a href="https://news-unbiased.vercel.app"><strong>🌐 Open Live Website → news-unbiased.vercel.app</strong></a>
  </p>
</div>

---

## Features

- **Latest News & 12 Categories** — Live feeds from 49 official Indian and international publisher RSS sources (`Politics`, `Technology`, `Business`, `Science`, `World News`, `India`, `Sports`, `Entertainment`, `Health`, `Environment`, `Education`, and `Lifestyle`).
- **Smart Search** — Search any topic using Bing News RSS combined with cached direct publisher feeds (with real publisher links and images).
- **AI Summary, Bias & Political Leaning** — Click any article for a neutral summary, bias intensity score, and political leaning meter (shown only for political news).
- **Cross-Publisher Comparison** — See how different outlets frame the same story: shared facts, differences in emphasis, conflicting claims, and missing context.
- **AI Fact-Checking** — Extracts verifiable claims and evaluates them against independent reporting with source links.
- **Coverage Diversity Indicator** — Shows how many publishers, parent media organizations, and Indian vs. international outlets are covering a story.
- **Story Timeline & Context** — View developments chronologically and generate AI-assisted context on what changed and what to watch next.
- **Audio Briefings** — Generates quick, standard, or detailed spoken news scripts with in-browser playback, timeline scrubbing, and speed/voice controls.
- **Multiple Viewing Modes** — Switch between **Card View**, **Compact List View**, and **Headline-Only View**.
- **Filters & Sorting** — Filter by publisher, publisher country, date range, image availability, and AI analysis; sort by newest, oldest, most covered, publisher, or relevance.
- **Light & Dark Mode** — Smooth theme switching with an iOS-inspired translucent header and dedicated mobile article page.
- **Accounts & BYOK Gemini** — Sign up with email/password or Google, and add your own Gemini API key in the profile menu to power AI features.

---

## Tech Stack

| Part | Stack |
|---|---|
| **Frontend** | React 19, CSS, Web Speech API |
| **Backend** | Python 3.13, FastAPI, Uvicorn, `feedparser` |
| **Database** | PostgreSQL (Supabase), SQLAlchemy |
| **AI** | Google Gemini API (bring your own key) |
| **Hosting** | Vercel (frontend) & Render (backend) |

---

## Try It

Visit **[https://news-unbiased.vercel.app](https://news-unbiased.vercel.app)** to browse the latest stories. Sign in and add your free Google Gemini API key from the profile menu (top right) to generate AI summaries, comparisons, fact-checks, timelines, and audio briefings.
