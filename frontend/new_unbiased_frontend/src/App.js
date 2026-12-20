import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Analytics } from '@vercel/analytics/react';
import {
  analyzeArticle,
  authenticateWithGoogle,
  compareArticle,
  deleteGoogleApiKey,
  factCheckArticle,
  fetchArticleAnalysis,
  fetchArticleComparison,
  fetchArticleFactCheck,
  fetchArticleImages,
  fetchAudioBriefingById,
  fetchAuthConfig,
  fetchCategories,
  fetchCategoryArticles,
  fetchCurrentUser,
  fetchHomepageFeed,
  fetchLatestAudioBriefing,
  generateAudioBriefing,
  loginUser,
  saveGoogleApiKey,
  searchArticles,
  signupUser,
} from './api/newsApi';
import { loadGoogleIdentityScript, requestGoogleAccessToken } from './auth/googleAuth';
import {
  ALLOWED_PLAYBACK_RATES,
  createTtsBriefingPlayer,
  isSpeechSynthesisSupported,
} from './audio/ttsPlayer';
import logo from './assets/logo.jpg';
import {
  CoverageDiversitySection,
  StoryTimelineSection,
} from './components/CoverageAndTimeline';
import { FilterSortBar, ViewModeToggle } from './components/FeedToolbar';
import './App.css';

const PAGE_SIZE = 15;
const VIEW_MODE_STORAGE_KEY = 'news_unbiased_view_mode';
const ALLOWED_VIEW_MODES = ['cards', 'list', 'headlines'];
const DEFAULT_FILTERS = {
  publishers: [],
  country: '',
  dateRange: '',
  dateFrom: '',
  dateTo: '',
  hasImage: false,
  hasAnalysis: false,
  sort: 'newest',
};

function getInitialViewMode() {
  try {
    const saved = window.localStorage.getItem(VIEW_MODE_STORAGE_KEY);
    if (ALLOWED_VIEW_MODES.includes(saved)) {
      return saved;
    }
  } catch (err) {
    // Ignore storage access errors.
  }
  return 'cards';
}

function readFiltersFromUrl() {
  try {
    const params = new URLSearchParams(window.location.search || '');
    const pubsRaw = params.get('publishers') || params.get('publisher') || '';
    const publishers = pubsRaw
      .split(',')
      .map((p) => p.trim())
      .filter(Boolean);
    return {
      publishers,
      country: (params.get('country') || '').trim().toUpperCase(),
      dateRange: (params.get('date_range') || '').trim().toLowerCase(),
      dateFrom: (params.get('date_from') || '').trim(),
      dateTo: (params.get('date_to') || '').trim(),
      hasImage: params.get('has_image') === 'true',
      hasAnalysis: params.get('has_analysis') === 'true',
      sort: (params.get('sort') || 'newest').trim().toLowerCase() || 'newest',
    };
  } catch (err) {
    return { ...DEFAULT_FILTERS };
  }
}

function syncFeedUrl({ mode, category, query, skip, filters }) {
  try {
    const params = new URLSearchParams();
    if (mode === 'category' && category && category !== DEFAULT_CATEGORY_ID) {
      params.set('category', category);
    } else if (mode === 'search' && query) {
      params.set('q', query);
    }
    if (skip > 0) {
      params.set('skip', String(skip));
    }
    if (filters && Array.isArray(filters.publishers) && filters.publishers.length > 0) {
      params.set('publishers', filters.publishers.join(','));
    }
    if (filters && filters.country) {
      params.set('country', filters.country);
    }
    if (filters && filters.dateRange) {
      params.set('date_range', filters.dateRange);
    }
    if (filters && filters.dateFrom) {
      params.set('date_from', filters.dateFrom);
    }
    if (filters && filters.dateTo) {
      params.set('date_to', filters.dateTo);
    }
    if (filters && filters.hasImage) {
      params.set('has_image', 'true');
    }
    if (filters && filters.hasAnalysis) {
      params.set('has_analysis', 'true');
    }
    if (filters && filters.sort && filters.sort !== 'newest') {
      params.set('sort', filters.sort);
    }
    const qs = params.toString();
    const nextUrl = `${window.location.pathname}${qs ? `?${qs}` : ''}`;
    if (`${window.location.pathname}${window.location.search}` !== nextUrl) {
      window.history.replaceState(window.history.state, '', nextUrl);
    }
  } catch (err) {
    // Ignore history API restrictions in non-browser test environments.
  }
}
const MOBILE_ARTICLE_PAGE_QUERY = '(max-width: 768px)';
const CATEGORY_CLIENT_CACHE_TTL_MS = 240_000;
const THEME_STORAGE_KEY = 'news_unbiased_theme';
const TOKEN_STORAGE_KEY = 'news_unbiased_token';
const DEFAULT_CATEGORY_ID = 'latest';
const DEFAULT_CATEGORIES = [
  { id: 'latest', name: 'Latest' },
  { id: 'politics', name: 'Politics' },
  { id: 'technology', name: 'Technology' },
  { id: 'business', name: 'Business' },
  { id: 'science', name: 'Science' },
  { id: 'world', name: 'World News' },
  { id: 'india', name: 'India' },
  { id: 'sports', name: 'Sports' },
  { id: 'entertainment', name: 'Entertainment' },
  { id: 'health', name: 'Health' },
  { id: 'environment', name: 'Environment' },
  { id: 'education', name: 'Education' },
  { id: 'lifestyle', name: 'Lifestyle' },
];
const IMAGE_POLL_DELAYS_MS = [2000, 4500, 7500, 11500, 16000, 22000];
const ANALYSIS_POLL_INTERVAL_MS = 1000;
const MAX_ANALYSIS_POLL_ATTEMPTS = 35;

function getArticleKey(article) {
  if (!article) {
    return '';
  }
  if (typeof article.link === 'string' && article.link.trim()) {
    return article.link.trim();
  }
  return article.id != null ? String(article.id) : '';
}

function waitWithAbort(ms, signal) {
  return new Promise((resolve, reject) => {
    if (signal && signal.aborted) {
      const err = new Error('Aborted');
      err.name = 'AbortError';
      reject(err);
      return;
    }
    const timer = setTimeout(() => {
      if (signal) {
        signal.removeEventListener('abort', onAbort);
      }
      resolve();
    }, ms);
    function onAbort() {
      clearTimeout(timer);
      const err = new Error('Aborted');
      err.name = 'AbortError';
      reject(err);
    }
    if (signal) {
      signal.addEventListener('abort', onAbort, { once: true });
    }
  });
}

function getInitialTheme() {
  try {
    const saved = window.localStorage.getItem(THEME_STORAGE_KEY);
    if (saved === 'dark' || saved === 'light') {
      return saved;
    }
  } catch (err) {
    // Ignore storage access errors.
  }
  return 'light';
}

function getInitialIsMobile() {
  if (typeof window === 'undefined') {
    return false;
  }
  if (typeof window.matchMedia === 'function') {
    return window.matchMedia(MOBILE_ARTICLE_PAGE_QUERY).matches;
  }
  return typeof window.innerWidth === 'number' && window.innerWidth <= 768;
}

function getInitialToken() {
  try {
    return window.localStorage.getItem(TOKEN_STORAGE_KEY) || '';
  } catch (err) {
    return '';
  }
}

function formatPublishedDate(published) {
  if (!published) {
    return 'Publication date unavailable';
  }
  const parsed = new Date(published);
  if (Number.isNaN(parsed.getTime())) {
    return String(published);
  }
  try {
    return parsed.toLocaleString(undefined, {
      dateStyle: 'medium',
      timeStyle: 'short',
    });
  } catch (err) {
    return parsed.toLocaleString();
  }
}

function extractArticleSource(title, link, explicitSource = null) {
  if (typeof explicitSource === 'string' && explicitSource.trim()) {
    return explicitSource.trim();
  }
  if (typeof title === 'string') {
    const separatorIndex = title.lastIndexOf(' - ');
    if (separatorIndex > 0) {
      const candidate = title.slice(separatorIndex + 3).trim();
      if (candidate && candidate.length <= 60) {
        return candidate;
      }
    }
  }

  if (typeof link === 'string' && link.trim()) {
    try {
      const hostname = new URL(link).hostname.replace(/^www\./i, '');
      if (hostname && hostname.toLowerCase() !== 'news.google.com') {
        return hostname;
      }
    } catch (err) {
      return null;
    }
  }

  return null;
}

function isSafeHttpUrl(url) {
  if (typeof url !== 'string' || !url.trim()) {
    return false;
  }
  try {
    const parsed = new URL(url);
    return (
      (parsed.protocol === 'http:' || parsed.protocol === 'https:') &&
      !parsed.username &&
      !parsed.password
    );
  } catch (err) {
    return false;
  }
}

function extractArticleImage(article) {
  if (!article) {
    return null;
  }
  const directImage = article.img_url || article.image_url || article.image;
  if (isSafeHttpUrl(directImage)) {
    return directImage;
  }
  if (typeof article.content === 'string' && article.content.includes('<img')) {
    const match = article.content.match(/<img[^>]+src=["']([^"']+)["']/i);
    if (match && isSafeHttpUrl(match[1])) {
      return match[1];
    }
  }
  return null;
}

function getBiasLevelLabel(biasScore) {
  if (biasScore <= 33) {
    return { label: 'Low Bias', className: 'bias-low' };
  }
  if (biasScore <= 66) {
    return { label: 'Moderate Bias', className: 'bias-medium' };
  }
  return { label: 'High Bias', className: 'bias-high' };
}

function GoogleLogoIcon() {
  return (
    <svg
      className="google-g-icon"
      viewBox="0 0 24 24"
      width="18"
      height="18"
      aria-hidden="true"
    >
      <path
        fill="#4285F4"
        d="M23.745 12.27c0-.7-.06-1.4-.19-2.07H12v4.51h6.6c-.29 1.52-1.14 2.82-2.4 3.68v3.05h3.88c2.27-2.09 3.665-5.17 3.665-9.17z"
      />
      <path
        fill="#34A853"
        d="M12 24c3.3 0 6.08-1.09 8.1-2.96l-3.88-3.05c-1.08.73-2.46 1.16-4.22 1.16-3.24 0-5.99-2.19-6.97-5.13H1.03v3.14C3.04 21.15 7.2 24 12 24z"
      />
      <path
        fill="#FBBC05"
        d="M5.03 14.02c-.25-.73-.39-1.52-.39-2.32s.14-1.59.39-2.32V6.24H1.03C.37 7.55 0 9.03 0 11.7s.37 4.15 1.03 5.46l4-3.14z"
      />
      <path
        fill="#EA4335"
        d="M12 4.75c1.79 0 3.4.62 4.67 1.82l3.5-3.5C18.07 1.19 15.3 0 12 0 7.2 0 3.04 2.85 1.03 6.24l4 3.14C6.01 6.94 8.76 4.75 12 4.75z"
      />
    </svg>
  );
}

function AuthModal({
  initialMode,
  pendingApiKeyAfterAuth,
  googleAuthBusy,
  onGoogleLogin,
  onClose,
  onSuccess,
}) {
  const [mode, setMode] = useState(initialMode || 'login');
  const [name, setName] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState(null);

  useEffect(() => {
    setMode(initialMode || 'login');
    setError(null);
  }, [initialMode]);

  useEffect(() => {
    function handleKeyDown(event) {
      if (event.key === 'Escape') {
        onClose();
      }
    }
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [onClose]);

  async function handleSubmit(event) {
    event.preventDefault();
    const cleanedEmail = email.trim();
    if (!cleanedEmail) {
      setError('Please enter your email address.');
      return;
    }
    if (mode === 'signup' && password.trim().length < 8) {
      setError('Password must be at least 8 characters long.');
      return;
    }
    if (!password) {
      setError('Please enter your password.');
      return;
    }

    setSubmitting(true);
    setError(null);
    try {
      const data =
        mode === 'signup'
          ? await signupUser({ name: name.trim(), email: cleanedEmail, password })
          : await loginUser({ email: cleanedEmail, password });
      onSuccess(data);
    } catch (err) {
      setError(err && err.message ? err.message : 'Authentication failed.');
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div
      className="auth-backdrop"
      role="presentation"
      onClick={(event) => {
        if (event.target === event.currentTarget) {
          onClose();
        }
      }}
    >
      <div
        className="auth-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="auth-modal-title"
      >
        <button
          type="button"
          className="pane-close-button auth-close-button"
          onClick={onClose}
          aria-label="Close authentication dialog"
        >
          &times;
        </button>

        <div className="auth-tabs" role="tablist">
          <button
            type="button"
            role="tab"
            aria-selected={mode === 'login'}
            className={`auth-tab ${mode === 'login' ? 'is-active' : ''}`}
            onClick={() => {
              setMode('login');
              setError(null);
            }}
          >
            Log in
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mode === 'signup'}
            className={`auth-tab ${mode === 'signup' ? 'is-active' : ''}`}
            onClick={() => {
              setMode('signup');
              setError(null);
            }}
          >
            Create account
          </button>
        </div>

        <h2 id="auth-modal-title" className="auth-title">
          {mode === 'login' ? 'Welcome back' : 'Create your account'}
        </h2>
        <p className="auth-subtitle">
          {pendingApiKeyAfterAuth
            ? 'Sign in or create an account to save your Google API key.'
            : 'Access your saved Google API key across sessions.'}
        </p>

        {error && (
          <div className="status-banner status-error auth-error" role="alert">
            <span>{error}</span>
          </div>
        )}

        <button
          type="button"
          className="google-auth-button"
          disabled={submitting || googleAuthBusy}
          onClick={() => onGoogleLogin({ onError: setError })}
        >
          <GoogleLogoIcon />
          <span>{googleAuthBusy ? 'Connecting to Google...' : 'Continue with Google'}</span>
        </button>

        <div className="auth-divider" aria-hidden="true">
          <span>or continue with email</span>
        </div>

        <form className="auth-form" onSubmit={handleSubmit}>
          {mode === 'signup' && (
            <div className="auth-field">
              <label htmlFor="auth-name">Name</label>
              <input
                id="auth-name"
                type="text"
                autoComplete="name"
                placeholder="Your name (optional)"
                value={name}
                onChange={(event) => setName(event.target.value)}
              />
            </div>
          )}

          <div className="auth-field">
            <label htmlFor="auth-email">Email</label>
            <input
              id="auth-email"
              type="email"
              autoComplete="email"
              placeholder="you@example.com"
              value={email}
              onChange={(event) => setEmail(event.target.value)}
            />
          </div>

          <div className="auth-field">
            <label htmlFor="auth-password">Password</label>
            <input
              id="auth-password"
              type="password"
              autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
              placeholder={
                mode === 'signup' ? 'At least 8 characters' : 'Enter your password'
              }
              value={password}
              onChange={(event) => setPassword(event.target.value)}
            />
          </div>

          <button type="submit" className="auth-submit-button" disabled={submitting}>
            {submitting
              ? mode === 'login'
                ? 'Logging in...'
                : 'Creating account...'
              : mode === 'login'
                ? 'Log in'
                : 'Create account'}
          </button>
        </form>
      </div>
    </div>
  );
}

function ArticleCard({
  article,
  isSelected,
  searchRevision,
  eagerLoad = true,
  viewMode = 'cards',
  onSelect,
}) {
  const [imgFailed, setImgFailed] = useState(false);
  const [imgLoaded, setImgLoaded] = useState(false);
  const imgRef = useRef(null);
  const source = extractArticleSource(article.title, article.link, article.source);
  const imageUrl = extractArticleImage(article);
  const showImage = Boolean(imageUrl && !imgFailed);

  useLayoutEffect(() => {
    setImgFailed(false);
    const imgEl = imgRef.current;
    if (eagerLoad && imageUrl && imgEl && imgEl.complete) {
      if (imgEl.naturalWidth > 0) {
        setImgLoaded(true);
      } else {
        setImgLoaded(false);
        setImgFailed(true);
      }
      return;
    }
    setImgLoaded(false);
  }, [eagerLoad, imageUrl, searchRevision]);

  if (viewMode === 'headlines') {
    return (
      <li className="article-grid-item is-headline-row">
        <button
          type="button"
          className={`article-card article-card-button is-headline-view ${isSelected ? 'is-selected' : ''}`}
          aria-pressed={isSelected}
          onClick={() => onSelect(article)}
        >
          <span className="headline-view-title">{article.title || 'Untitled article'}</span>
          <span className="headline-view-meta">
            {source && <span className="article-source">{source}</span>}
            <time className="article-date" dateTime={article.published || undefined}>
              {formatPublishedDate(article.published)}
            </time>
            {isSelected && <span className="headline-active-dot" aria-label="Selected" />}
          </span>
        </button>
      </li>
    );
  }

  return (
    <li className={`article-grid-item ${viewMode === 'list' ? 'is-list-row' : ''}`}>
      <button
        type="button"
        className={`article-card article-card-button ${viewMode === 'list' ? 'is-list-view' : ''} ${isSelected ? 'is-selected' : ''}`}
        aria-pressed={isSelected}
        onClick={() => onSelect(article)}
      >
        <div className={`article-media ${viewMode === 'list' ? 'is-list-thumb' : ''}`}>
          {showImage ? (
            <>
              {!imgLoaded && <div className="article-image-shimmer" aria-hidden="true" />}
              <img
                key={imageUrl}
                ref={imgRef}
                className={`article-image ${imgLoaded ? 'is-loaded' : 'is-loading'}`}
                src={imageUrl}
                alt={article.title || 'Article image'}
                loading={eagerLoad ? 'eager' : 'lazy'}
                decoding="async"
                referrerPolicy="no-referrer"
                onLoad={() => setImgLoaded(true)}
                onError={() => {
                  setImgLoaded(false);
                  setImgFailed(true);
                }}
              />
            </>
          ) : (
            <div className="article-image-placeholder" aria-hidden="true">
              <img src={logo} alt="" className="placeholder-logo" />
            </div>
          )}
        </div>

        <div className="article-body">
          <div className="article-top-meta">
            {source && <span className="article-source">{source}</span>}
            <time className="article-date" dateTime={article.published || undefined}>
              {formatPublishedDate(article.published)}
            </time>
          </div>

          <h2 className="article-title">{article.title || 'Untitled article'}</h2>

          {viewMode !== 'list' && (
            <div className="article-card-footer">
              <span className="card-cta">
                {isSelected ? 'Viewing AI analysis' : 'AI summary & bias check'}
              </span>
            </div>
          )}
        </div>
      </button>
    </li>
  );
}

function getPublisherMonogram(name) {
  const cleaned = typeof name === 'string' ? name.trim() : '';
  if (!cleaned) {
    return 'NP';
  }
  const words = cleaned.split(/\s+/).filter(Boolean);
  if (words.length >= 2) {
    return `${words[0][0]}${words[1][0]}`.toUpperCase();
  }
  return cleaned.slice(0, 2).toUpperCase();
}

function ComparedPublisherCard({ item }) {
  const [logoFailed, setLogoFailed] = useState(false);
  const validLink = isSafeHttpUrl(item && item.link);
  const itemImgUrl = item && item.img_url;
  const hasImg = Boolean(item && isSafeHttpUrl(itemImgUrl) && !logoFailed);
  const publisherName = (item && item.source) || 'Publisher';

  useEffect(() => {
    setLogoFailed(false);
  }, [itemImgUrl]);

  return (
    <article className="comparison-card">
      <div className="comparison-card-header">
        <div className="comparison-publisher-badge">
          {hasImg ? (
            <img
              className="comparison-publisher-thumb"
              src={item.img_url}
              alt=""
              loading="lazy"
              referrerPolicy="no-referrer"
              onError={() => setLogoFailed(true)}
            />
          ) : (
            <span className="comparison-publisher-monogram" aria-hidden="true">
              {getPublisherMonogram(publisherName)}
            </span>
          )}
          <span className="comparison-publisher-name">{publisherName}</span>
        </div>
        {item && item.published && (
          <time className="comparison-card-date" dateTime={item.published}>
            {formatPublishedDate(item.published)}
          </time>
        )}
      </div>

      <h4 className="comparison-card-title">{(item && item.title) || 'Untitled article'}</h4>

      {item && item.summary && <p className="comparison-card-summary">{item.summary}</p>}
      {item && item.observations && (
        <p className="comparison-card-observations">
          <strong>Emphasis:</strong> {item.observations}
        </p>
      )}

      <div className="comparison-card-footer">
        <span className="comparison-depth-tag">
          {item && item.content_source === 'full_article' ? 'Full article' : 'RSS snippet'}
        </span>
        {validLink && (
          <a
            className="comparison-card-link"
            href={item.link}
            target="_blank"
            rel="noopener noreferrer"
          >
            Read article
          </a>
        )}
      </div>
    </article>
  );
}

const FACT_CHECK_STATUS_META = {
  supported: {
    label: 'Supported',
    icon: '✓',
    className: 'factcheck-badge-supported',
  },
  partially_supported: {
    label: 'Partially Supported',
    icon: '◐',
    className: 'factcheck-badge-partial',
  },
  contradicted: {
    label: 'Contradicted',
    icon: '✕',
    className: 'factcheck-badge-contradicted',
  },
  insufficient_evidence: {
    label: 'Insufficient Evidence',
    icon: '?',
    className: 'factcheck-badge-insufficient',
  },
};

function getFactCheckStatusMeta(statusValue) {
  const key = typeof statusValue === 'string' ? statusValue.trim().toLowerCase() : '';
  return FACT_CHECK_STATUS_META[key] || FACT_CHECK_STATUS_META.insufficient_evidence;
}

function getFactCheckConfidenceLabel(confidence) {
  const key = typeof confidence === 'string' ? confidence.trim().toLowerCase() : '';
  if (key === 'high') {
    return 'High confidence';
  }
  if (key === 'medium') {
    return 'Medium confidence';
  }
  return 'Low confidence';
}

function getClaimTypeLabel(claimType) {
  const map = {
    numerical: 'Statistic',
    attributed_statement: 'Statement',
    policy_decision: 'Policy',
    scientific_economic: 'Data / Research',
    event_fact: 'Event Fact',
  };
  return map[claimType] || 'Factual Claim';
}

function FactCheckEvidenceList({ items, variant }) {
  if (!Array.isArray(items) || items.length === 0) {
    return null;
  }
  const heading =
    variant === 'contradicting' ? 'Contradicting Evidence' : 'Supporting Evidence';
  return (
    <div
      className={`factcheck-evidence-group factcheck-evidence-${variant}`}
      aria-label={heading}
    >
      <h5 className="factcheck-evidence-heading">{heading}</h5>
      <ul className="factcheck-evidence-list">
        {items.map((ev, idx) => {
          const validUrl = ev && isSafeHttpUrl(ev.url);
          const publisher = (ev && ev.publisher) || 'Source';
          return (
            <li
              key={(ev && `${ev.source_id || ''}-${ev.url || idx}`) || idx}
              className="factcheck-evidence-item"
            >
              {ev && ev.passage && (
                <blockquote className="factcheck-evidence-passage">
                  &ldquo;{ev.passage}&rdquo;
                </blockquote>
              )}
              <div className="factcheck-evidence-meta">
                <span className="factcheck-evidence-publisher">{publisher}</span>
                {ev && ev.published && (
                  <time className="factcheck-evidence-date" dateTime={ev.published}>
                    {formatPublishedDate(ev.published)}
                  </time>
                )}
                <span className="comparison-depth-tag">
                  {ev && ev.content_source === 'full_article' ? 'Full article' : 'RSS snippet'}
                </span>
                {validUrl && (
                  <a
                    className="comparison-card-link"
                    href={ev.url}
                    target="_blank"
                    rel="noopener noreferrer"
                  >
                    View source
                  </a>
                )}
              </div>
            </li>
          );
        })}
      </ul>
    </div>
  );
}

function FactCheckedClaimCard({ claim }) {
  const statusMeta = getFactCheckStatusMeta(claim && claim.status);
  const confidenceLabel = getFactCheckConfidenceLabel(claim && claim.confidence);
  const citedUrls = new Set();
  const collectUrl = (ev) => {
    if (ev && typeof ev.url === 'string' && ev.url.trim()) {
      citedUrls.add(ev.url.trim());
    }
  };
  if (claim && Array.isArray(claim.supporting_evidence)) {
    claim.supporting_evidence.forEach(collectUrl);
  }
  if (claim && Array.isArray(claim.contradicting_evidence)) {
    claim.contradicting_evidence.forEach(collectUrl);
  }
  const extraLinks =
    claim && Array.isArray(claim.source_links)
      ? claim.source_links.filter((u) => isSafeHttpUrl(u) && !citedUrls.has(u.trim()))
      : [];

  return (
    <article className="factcheck-claim-card">
      <div className="factcheck-claim-header">
        <span
          className={`factcheck-status-badge ${statusMeta.className}`}
          aria-label={`Verification status: ${statusMeta.label}`}
        >
          <span className="factcheck-status-icon" aria-hidden="true">
            {statusMeta.icon}
          </span>
          <span>{statusMeta.label}</span>
        </span>
        <div className="factcheck-claim-tags">
          {claim && claim.claim_type && (
            <span className="factcheck-type-tag">{getClaimTypeLabel(claim.claim_type)}</span>
          )}
          <span className="factcheck-confidence-tag">{confidenceLabel}</span>
        </div>
      </div>

      <p className="factcheck-claim-text">{(claim && claim.claim_text) || ''}</p>

      {claim && claim.explanation && (
        <p className="factcheck-claim-explanation">{claim.explanation}</p>
      )}

      <FactCheckEvidenceList
        items={claim && claim.supporting_evidence}
        variant="supporting"
      />
      <FactCheckEvidenceList
        items={claim && claim.contradicting_evidence}
        variant="contradicting"
      />

      {extraLinks.length > 0 && (
        <div className="factcheck-extra-links">
          {extraLinks.map((url) => (
            <a
              key={url}
              className="comparison-card-link"
              href={url}
              target="_blank"
              rel="noopener noreferrer"
            >
              Source link
            </a>
          ))}
        </div>
      )}

      {claim && claim.limitations && (
        <p className="factcheck-claim-limitations">
          <strong>Note:</strong> {claim.limitations}
        </p>
      )}
    </article>
  );
}

const BRIEFING_DURATION_OPTIONS = [
  { id: 'quick', label: 'Quick', meta: '~2 min' },
  { id: 'standard', label: 'Standard', meta: '~5 min' },
  { id: 'detailed', label: 'Detailed', meta: '~10 min' },
];

function formatClockTime(totalSec) {
  const safe = Math.max(0, Math.round(Number(totalSec) || 0));
  const mins = Math.floor(safe / 60);
  const secs = safe % 60;
  return `${mins}:${secs.toString().padStart(2, '0')}`;
}

function formatBriefingDurationEstimate(totalSec) {
  const safe = Math.max(0, Math.round(Number(totalSec) || 0));
  if (safe < 60) {
    return `~${safe} sec`;
  }
  const mins = Math.floor(safe / 60);
  const secs = safe % 60;
  return secs >= 15 ? `~${mins} min ${secs} sec` : `~${mins} min`;
}

function DailyBriefingSection({
  briefing,
  durationType,
  loading,
  statusText,
  error,
  ttsState,
  isSignedIn,
  selectedArticle,
  onSelectDuration,
  onGenerate,
  onRegenerate,
  onPlayPause,
  onRestart,
  onChangeRate,
  onChangeVoice,
  onSeek,
  onJumpToStory,
  onNavigateToArticle,
  onClose,
  onOpenApiKeySetup,
}) {
  const selectedDurationMeta =
    BRIEFING_DURATION_OPTIONS.find((opt) => opt.id === durationType) ||
    BRIEFING_DURATION_OPTIONS[1];
  const hasCompleted = Boolean(
    briefing && briefing.status === 'completed' && briefing.script
  );
  const stories =
    hasCompleted && Array.isArray(briefing.articles) ? briefing.articles : [];
  const storyCount = hasCompleted
    ? briefing.story_count || stories.length
    : 0;
  const playLabel =
    ttsState.status === 'playing'
      ? 'Pause'
      : ttsState.status === 'paused'
        ? 'Resume'
        : 'Play Briefing';
  const needsApiKeyOrAuth =
    typeof error === 'string' &&
    /api key|log in|authentication/i.test(error);

  function handleTimelineClick(event) {
    if (!ttsState.supported || typeof onSeek !== 'function') {
      return;
    }
    const rect = event.currentTarget.getBoundingClientRect();
    const width = rect && rect.width ? rect.width : 0;
    if (width <= 0) {
      return;
    }
    const ratio = Math.max(0, Math.min(1, (event.clientX - rect.left) / width));
    onSeek(ratio);
  }

  function handleTimelineKeyDown(event) {
    if (!ttsState.supported || typeof onSeek !== 'function') {
      return;
    }
    const currentRatio = (ttsState.progress || 0) / 100;
    if (event.key === 'ArrowRight' || event.key === 'ArrowUp') {
      event.preventDefault();
      onSeek(Math.min(1, currentRatio + 0.05));
    } else if (event.key === 'ArrowLeft' || event.key === 'ArrowDown') {
      event.preventDefault();
      onSeek(Math.max(0, currentRatio - 0.05));
    }
  }

  return (
    <section
      className="briefing-section"
      aria-label="Daily Briefing"
      aria-labelledby="daily-briefing-heading"
    >
      <div className="briefing-header">
        <div>
          <span className="analysis-pane-eyebrow">Audio News Digest</span>
          <h2 id="daily-briefing-heading" className="briefing-heading">
            Your Daily News Briefing
          </h2>
          <p className="briefing-subtitle">
            Listen to a natural, conversational summary of today&rsquo;s top independent stories.
          </p>
        </div>

        <button
          type="button"
          className="pane-close-button"
          onClick={onClose}
          aria-label="Close daily briefing"
        >
          &times;
        </button>
      </div>

      <div className="briefing-toolbar">
        <div
          className="briefing-duration-group"
          role="group"
          aria-label="Briefing duration options"
        >
          {BRIEFING_DURATION_OPTIONS.map((option) => {
            const isSelected = durationType === option.id;
            return (
              <button
                key={option.id}
                type="button"
                className={`briefing-duration-pill ${isSelected ? 'is-selected' : ''}`}
                aria-pressed={isSelected}
                onClick={() => onSelectDuration(option.id)}
              >
                <span>{option.label}</span>
                <span className="briefing-duration-meta">{option.meta}</span>
              </button>
            );
          })}
        </div>

        <div className="briefing-actions">
          {hasCompleted ? (
            <button
              type="button"
              className="comparison-refresh-button"
              onClick={onRegenerate}
              disabled={loading}
            >
              Regenerate Briefing
            </button>
          ) : (
            <button
              type="button"
              className="comparison-trigger-button"
              onClick={onGenerate}
              disabled={loading}
            >
              Generate Briefing
            </button>
          )}
        </div>
      </div>

      {hasCompleted && (
        <div className="briefing-meta-row">
          <span className="briefing-meta-pill">
            Date: {briefing.briefing_date}
          </span>
          <span className="briefing-meta-pill">
            Duration: {formatBriefingDurationEstimate(briefing.estimated_duration_seconds)}
          </span>
          <span className="briefing-meta-pill">
            {storyCount} {storyCount === 1 ? 'story' : 'stories'} included
          </span>
          <span className="comparison-depth-tag">
            {briefing.source_context_mode === 'full_article'
              ? 'Full articles'
              : briefing.source_context_mode === 'mixed'
                ? 'Mixed sources'
                : 'RSS snippets'}
          </span>
        </div>
      )}

      {loading && (
        <div className="status-banner status-loading" role="status" aria-live="polite">
          {statusText || `Preparing your ${selectedDurationMeta.label.toLowerCase()} daily briefing...`}
        </div>
      )}

      {error && !loading && (
        <div className="status-banner status-error" role="alert">
          <span>{error}</span>
          <div className="error-actions">
            {needsApiKeyOrAuth && (
              <button
                type="button"
                className="retry-button"
                onClick={onOpenApiKeySetup}
              >
                {isSignedIn ? 'Add Google API Key' : 'Log in'}
              </button>
            )}
            <button
              type="button"
              className="retry-button"
              onClick={onGenerate}
            >
              Retry
            </button>
          </div>
        </div>
      )}

      {!hasCompleted && !loading && !error && (
        <div className="briefing-empty-state">
          <p>
            No {selectedDurationMeta.label.toLowerCase()} audio briefing is loaded yet for today.
            Choose a duration above and click <strong>Generate Briefing</strong> (uses your Google API key tokens).
          </p>
        </div>
      )}

      {hasCompleted && !loading && (
        <>
          <div className="briefing-player-card" aria-label="Briefing audio player">
            <div className="briefing-player-controls">
              <button
                type="button"
                className="briefing-play-button"
                onClick={onPlayPause}
                disabled={!ttsState.supported}
              >
                {playLabel}
              </button>
              <button
                type="button"
                className="briefing-secondary-button"
                onClick={onRestart}
                disabled={!ttsState.supported}
              >
                Restart
              </button>

              <div className="briefing-speed-group" aria-label="Playback speed">
                <span className="briefing-speed-label">Speed:</span>
                {ALLOWED_PLAYBACK_RATES.map((speed) => (
                  <button
                    key={speed}
                    type="button"
                    className={`briefing-speed-pill ${
                      ttsState.rate === speed ? 'is-active' : ''
                    }`}
                    aria-pressed={ttsState.rate === speed}
                    onClick={() => onChangeRate(speed)}
                    disabled={!ttsState.supported}
                  >
                    {speed}x
                  </button>
                ))}
              </div>

              {Array.isArray(ttsState.availableVoices) &&
                ttsState.availableVoices.length > 0 && (
                  <label className="briefing-voice-group">
                    <span className="briefing-speed-label">Voice:</span>
                    <select
                      className="briefing-voice-select"
                      aria-label="Briefing voice model"
                      value={ttsState.activeVoiceUri || ''}
                      onChange={(event) => onChangeVoice(event.target.value)}
                      disabled={!ttsState.supported}
                    >
                      {ttsState.availableVoices.map((voiceOpt) => (
                        <option key={voiceOpt.id} value={voiceOpt.id}>
                          {voiceOpt.name}
                        </option>
                      ))}
                    </select>
                  </label>
                )}
            </div>

            <div className="briefing-progress-wrap">
              <div className="briefing-now-playing">
                <span className="briefing-now-label">
                  {ttsState.status === 'playing'
                    ? 'Now playing:'
                    : ttsState.status === 'paused'
                      ? 'Paused on:'
                      : ttsState.status === 'ended'
                        ? 'Finished:'
                        : 'Ready:'}
                </span>
                <span className="briefing-now-title">
                  {ttsState.currentHeadline || `${selectedDurationMeta.label} News Briefing`}
                </span>
                <span className="briefing-time-readout">
                  {formatClockTime(ttsState.elapsedSeconds)} /{' '}
                  {formatClockTime(
                    ttsState.totalSeconds || briefing.estimated_duration_seconds
                  )}
                </span>
              </div>

              <div
                className={`briefing-progress-track ${
                  ttsState.supported ? 'is-interactive' : ''
                }`}
                role="slider"
                tabIndex={ttsState.supported ? 0 : -1}
                aria-valuenow={ttsState.progress}
                aria-valuemin={0}
                aria-valuemax={100}
                aria-label="Audio briefing timeline"
                title={
                  ttsState.supported
                    ? 'Click anywhere on the timeline to skip to that timestamp'
                    : undefined
                }
                onClick={handleTimelineClick}
                onKeyDown={handleTimelineKeyDown}
              >
                <div
                  className="briefing-progress-fill"
                  style={{ width: `${ttsState.progress}%` }}
                >
                  <span className="briefing-progress-thumb" aria-hidden="true" />
                </div>
              </div>
            </div>

            {(!ttsState.supported || ttsState.status === 'error') && ttsState.errorMessage && (
              <p className="analysis-limited-note">{ttsState.errorMessage}</p>
            )}
          </div>

          <details className="briefing-script-details">
            <summary className="briefing-script-toggle">
              Read spoken briefing transcript
            </summary>
            <div className="briefing-script-body">{briefing.script}</div>
          </details>

          {stories.length > 0 && (
            <div className="briefing-stories-section">
              <h3 className="briefing-stories-heading">Stories in This Briefing</h3>
              <ol className="briefing-stories-list">
                {stories.map((story) => {
                  const isActivePlaying =
                    ttsState.currentStoryIndex === story.story_index &&
                    (ttsState.status === 'playing' || ttsState.status === 'paused');
                  const isSelectedForAnalysis = Boolean(
                    selectedArticle && getArticleKey(selectedArticle) === getArticleKey(story)
                  );
                  const validUrl = isSafeHttpUrl(story.link);

                  return (
                    <li
                      key={`${story.story_index}-${story.link}`}
                      className={`briefing-story-card ${
                        isActivePlaying ? 'is-playing-story' : ''
                      } ${isSelectedForAnalysis ? 'is-selected-story' : ''}`}
                    >
                      <button
                        type="button"
                        className="briefing-story-seek-button"
                        onClick={() => onJumpToStory(story.story_index)}
                        disabled={!ttsState.supported}
                        aria-label={`Skip audio briefing to Story ${story.story_index}: ${story.title}`}
                        title={
                          ttsState.supported
                            ? 'Click to skip audio briefing to this story'
                            : undefined
                        }
                      >
                        <div className="briefing-story-top">
                          <div className="briefing-story-badges">
                            <span className="briefing-story-index">
                              Story {story.story_index}
                            </span>
                            {story.topic && (
                              <span className="factcheck-type-tag">{story.topic}</span>
                            )}
                            {story.source && (
                              <span className="article-source">{story.source}</span>
                            )}
                          </div>
                          {story.published && (
                            <time className="article-date" dateTime={story.published}>
                              {formatPublishedDate(story.published)}
                            </time>
                          )}
                        </div>

                        <h4 className="briefing-story-title">{story.title}</h4>
                        {story.summary && (
                          <p className="briefing-story-summary">{story.summary}</p>
                        )}
                      </button>

                      <div className="briefing-story-actions">
                        {ttsState.supported && (
                          <button
                            type="button"
                            className="comparison-refresh-button"
                            onClick={() => onJumpToStory(story.story_index)}
                          >
                            {isActivePlaying ? 'Replay story' : 'Play from story'}
                          </button>
                        )}
                        <button
                          type="button"
                          className="comparison-refresh-button"
                          onClick={() => onNavigateToArticle(story)}
                        >
                          Inspect AI Analysis
                        </button>
                        {validUrl && (
                          <a
                            className="comparison-card-link"
                            href={story.link}
                            target="_blank"
                            rel="noopener noreferrer"
                          >
                            Read original
                          </a>
                        )}
                      </div>
                    </li>
                  );
                })}
              </ol>
            </div>
          )}
        </>
      )}
    </section>
  );
}

function ArticleAnalysisPanel({
  article,
  analysis,
  loading,
  loadingMessage,
  error,
  comparison,
  comparisonLoading,
  comparisonStatusText,
  comparisonError,
  factCheck,
  factCheckLoading,
  factCheckStatusText,
  factCheckError,
  isSignedIn,
  authToken = null,
  isMobilePage = false,
  onClose,
  onRetry,
  onReanalyze,
  onCompare,
  onRetryComparison,
  onRecompare,
  onFactCheck,
  onRetryFactCheck,
  onRecheckFactCheck,
  onOpenApiKeySetup,
}) {
  const [imgFailed, setImgFailed] = useState(false);

  const source = extractArticleSource(article.title, article.link, article.source);
  const imageUrl = extractArticleImage(article);
  const showImage = Boolean(imageUrl && !imgFailed);

  useEffect(() => {
    setImgFailed(false);
  }, [article, imageUrl]);

  useEffect(() => {
    function handleKeyDown(event) {
      if (event.key === 'Escape') {
        onClose();
      }
    }
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [onClose]);
  const validLink = isSafeHttpUrl(article.link);

  const showPoliticalLeaning =
    Boolean(analysis) &&
    analysis.is_political !== false &&
    Boolean(analysis.bias_leaning) &&
    typeof analysis.bias_leaning_score === 'number';
  const leaningScore = showPoliticalLeaning
    ? Math.max(-100, Math.min(100, analysis.bias_leaning_score))
    : 0;
  const leaningPercent = ((leaningScore + 100) / 2).toFixed(1);
  const biasScore =
    analysis && typeof analysis.bias_score === 'number'
      ? Math.max(0, Math.min(100, analysis.bias_score))
      : 0;
  const biasMeta = getBiasLevelLabel(biasScore);

  const needsApiKey =
    typeof error === 'string' &&
    /api key|gemini_api_key|log in|authentication/i.test(error);

  const ContainerTag = isMobilePage ? 'section' : 'aside';

  return (
    <ContainerTag
      className={`analysis-pane ${isMobilePage ? 'is-mobile-page' : ''}`}
      aria-label="Article AI analysis"
      aria-labelledby="analysis-article-title"
    >
      <div className="analysis-pane-topbar">
        <span className="analysis-pane-eyebrow">AI Article Analysis</span>
        {!isMobilePage && (
          <button
            type="button"
            className="pane-close-button"
            onClick={() => onClose()}
            aria-label="Close analysis panel"
          >
            &times;
          </button>
        )}
      </div>

      {showImage && (
        <div className="pane-media">
          <img
            key={imageUrl}
            className="pane-image"
            src={imageUrl}
            alt={article.title || 'Article image'}
            referrerPolicy="no-referrer"
            onError={() => setImgFailed(true)}
          />
        </div>
      )}

      <div className="pane-body">
        <div className="article-top-meta">
          {source && <span className="article-source">{source}</span>}
          <time className="article-date" dateTime={article.published || undefined}>
            {formatPublishedDate(article.published)}
          </time>
        </div>

        <h2 id="analysis-article-title" className="pane-title">
          {article.title || 'Untitled article'}
        </h2>

        {loading && (
          <div className="status-banner status-loading" role="status">
            {loadingMessage || 'Generating AI summary and bias analysis...'}
          </div>
        )}

        {error && (
          <div className="status-banner status-error" role="alert">
            <span>{error}</span>
            <div className="error-actions">
              {needsApiKey && (
                <button
                  type="button"
                  className="retry-button"
                  onClick={onOpenApiKeySetup}
                >
                  {isSignedIn ? 'Add Google API Key' : 'Log in'}
                </button>
              )}
              <button
                type="button"
                className="retry-button"
                onClick={onRetry}
                disabled={loading}
              >
                Retry
              </button>
            </div>
          </div>
        )}

        {analysis && !loading && (
          <div className="analysis-sections">
            <section className="analysis-section">
              <div className="analysis-header-row">
                <h3 className="analysis-heading">AI Summary</h3>
                <span className="analysis-source-pill">
                  {analysis.analysis_source === 'full_article'
                    ? 'Full article'
                    : 'Headline & snippet'}
                </span>
              </div>
              {analysis.analysis_source !== 'full_article' && (
                <p className="analysis-limited-note">
                  Limited source material: full article extraction was unavailable, so this
                  analysis uses the headline and RSS snippet.
                </p>
              )}
              <p className="analysis-summary-text">{analysis.summary}</p>
            </section>

            <section className="analysis-section" aria-label="Bias meter">
              <h3 className="analysis-heading">Bias Meter</h3>

              {showPoliticalLeaning && (
                <div className="meter-block">
                  <div className="meter-label-row">
                    <span>Political Leaning</span>
                    <strong>
                      {analysis.bias_leaning} (
                      {leaningScore > 0 ? `+${leaningScore}` : leaningScore})
                    </strong>
                  </div>
                  <div
                    className="leaning-track"
                    aria-label={`Political leaning: ${analysis.bias_leaning}`}
                  >
                    <div className="leaning-center-tick" />
                    <div
                      className="leaning-marker"
                      style={{ left: `${leaningPercent}%` }}
                      title={`Leaning score: ${leaningScore}`}
                    />
                  </div>
                  <div className="leaning-scale-labels">
                    <span>Left</span>
                    <span>Center</span>
                    <span>Right</span>
                  </div>
                </div>
              )}

              <div className="meter-block">
                <div className="meter-label-row">
                  <span>Bias Intensity</span>
                  <strong>
                    {biasScore}% ({biasMeta.label})
                  </strong>
                </div>
                <div
                  className="bias-progress-track"
                  role="progressbar"
                  aria-valuenow={biasScore}
                  aria-valuemin={0}
                  aria-valuemax={100}
                  aria-label="Bias intensity score"
                >
                  <div
                    className={`bias-progress-fill ${biasMeta.className}`}
                    style={{ width: `${biasScore}%` }}
                  />
                </div>
              </div>

              <p className="bias-explanation">{analysis.bias_explanation}</p>

              {Array.isArray(analysis.key_indicators) &&
                analysis.key_indicators.length > 0 && (
                  <ul className="indicator-list">
                    {analysis.key_indicators.map((indicator, idx) => (
                      <li key={idx} className="indicator-chip">
                        {indicator}
                      </li>
                    ))}
                  </ul>
                )}
            </section>

            <section
              className="analysis-section comparison-section"
              aria-label="How Other Publishers Cover This Story"
            >
              <div className="analysis-header-row">
                <h3 className="analysis-heading">How Other Publishers Cover This Story</h3>
                {comparison && !comparisonLoading && (
                  <button
                    type="button"
                    className="comparison-refresh-button"
                    onClick={onRecompare}
                  >
                    Refresh
                  </button>
                )}
              </div>

              {!comparison && !comparisonLoading && !comparisonError && (
                <div className="comparison-prompt-box">
                  <p className="comparison-prompt-copy">
                    Discover how other publishers frame this event, highlight common facts, and spot conflicting claims. Generating a new comparison uses your Google API key tokens.
                  </p>
                  <button
                    type="button"
                    className="comparison-trigger-button"
                    onClick={onCompare}
                  >
                    Compare Publishers
                  </button>
                </div>
              )}

              {comparisonLoading && (
                <div className="status-banner status-loading" aria-live="polite">
                  {comparisonStatusText || 'Finding related publisher coverage & comparing...'}
                </div>
              )}

              {comparisonError && !comparisonLoading && (
                <div className="status-banner status-error" role="alert">
                  <span>{comparisonError}</span>
                  <div className="error-actions">
                    {/api key|log in|authentication/i.test(comparisonError) && (
                      <button
                        type="button"
                        className="retry-button"
                        onClick={onOpenApiKeySetup}
                      >
                        {isSignedIn ? 'Add Google API Key' : 'Log in'}
                      </button>
                    )}
                    <button
                      type="button"
                      className="retry-button"
                      onClick={onRetryComparison}
                    >
                      Retry Comparison
                    </button>
                  </div>
                </div>
              )}

              {comparison && !comparisonLoading && (
                <div className="comparison-content">
                  {comparison.source_context_mode !== 'full_article' && (
                    <p className="analysis-limited-note">
                      {comparison.source_context_mode === 'mixed'
                        ? 'Partial source depth: full text was available for some publishers while others relied on RSS snippets.'
                        : 'Limited source material: full article extraction was unavailable, so this comparison relies on headlines and RSS snippets.'}
                    </p>
                  )}

                  {Array.isArray(comparison.compared_articles) &&
                  comparison.compared_articles.length > 0 ? (
                    <>
                      <div className="comparison-cards-list">
                        {comparison.compared_articles.map((item, idx) => (
                          <ComparedPublisherCard
                            key={(item && item.link) || idx}
                            item={item}
                          />
                        ))}
                      </div>

                      {Array.isArray(comparison.common_facts) &&
                        comparison.common_facts.length > 0 && (
                          <div className="comparison-block">
                            <h4 className="comparison-subheading">Commonly Reported Facts</h4>
                            <ul className="comparison-list">
                              {comparison.common_facts.map((entry, idx) => (
                                <li key={idx}>
                                  <span>{entry.fact}</span>
                                  {Array.isArray(entry.cited_publishers) &&
                                    entry.cited_publishers.length > 0 && (
                                      <span className="comparison-citations">
                                        {' '}
                                        ({entry.cited_publishers.join(', ')})
                                      </span>
                                    )}
                                </li>
                              ))}
                            </ul>
                          </div>
                        )}

                      {Array.isArray(comparison.coverage_differences) &&
                        comparison.coverage_differences.length > 0 && (
                          <div className="comparison-block">
                            <h4 className="comparison-subheading">Differences in Coverage</h4>
                            <ul className="comparison-list">
                              {comparison.coverage_differences.map((entry, idx) => (
                                <li key={idx}>
                                  <strong>{entry.publisher}</strong>
                                  {entry.emphasis ? ` (${entry.emphasis})` : ''}: {entry.detail}
                                </li>
                              ))}
                            </ul>
                          </div>
                        )}

                      {Array.isArray(comparison.conflicting_claims) &&
                        comparison.conflicting_claims.length > 0 && (
                          <div className="comparison-block">
                            <h4 className="comparison-subheading">Conflicting Claims</h4>
                            <div className="comparison-conflicts">
                              {comparison.conflicting_claims.map((conflict, idx) => (
                                <div key={idx} className="comparison-conflict-item">
                                  <strong>{conflict.topic}</strong>
                                  <ul className="comparison-list">
                                    {Array.isArray(conflict.claims) &&
                                      conflict.claims.map((pos, pIdx) => (
                                        <li key={pIdx}>
                                          <strong>{pos.publisher}:</strong> {pos.claim}
                                        </li>
                                      ))}
                                  </ul>
                                  {conflict.resolution_note && (
                                    <p className="comparison-note">{conflict.resolution_note}</p>
                                  )}
                                </div>
                              ))}
                            </div>
                          </div>
                        )}

                      {comparison.headline_framing &&
                        (comparison.headline_framing.summary ||
                          (Array.isArray(comparison.headline_framing.comparisons) &&
                            comparison.headline_framing.comparisons.length > 0)) && (
                          <div className="comparison-block">
                            <h4 className="comparison-subheading">
                              Headline and Framing Analysis
                            </h4>
                            {comparison.headline_framing.summary && (
                              <p className="comparison-note">
                                {comparison.headline_framing.summary}
                              </p>
                            )}
                            {Array.isArray(comparison.headline_framing.comparisons) &&
                              comparison.headline_framing.comparisons.length > 0 && (
                                <ul className="comparison-list">
                                  {comparison.headline_framing.comparisons.map((note, idx) => (
                                    <li key={idx}>
                                      <strong>{note.publisher}:</strong> &ldquo;{note.headline}&rdquo;
                                      {' — '}
                                      {note.wording_and_tone}
                                    </li>
                                  ))}
                                </ul>
                              )}
                          </div>
                        )}

                      {Array.isArray(comparison.missing_context) &&
                        comparison.missing_context.length > 0 && (
                          <div className="comparison-block">
                            <h4 className="comparison-subheading">Missing Context</h4>
                            <ul className="comparison-list">
                              {comparison.missing_context.map((entry, idx) => (
                                <li key={idx}>
                                  <span>{entry.detail}</span>
                                  {Array.isArray(entry.reported_by) &&
                                    entry.reported_by.length > 0 && (
                                      <span className="comparison-citations">
                                        {' '}
                                        (Reported by: {entry.reported_by.join(', ')})
                                      </span>
                                    )}
                                  {entry.context_note ? ` — ${entry.context_note}` : ''}
                                </li>
                              ))}
                            </ul>
                          </div>
                        )}

                      {comparison.overall_comparison && (
                        <div className="comparison-block">
                          <h4 className="comparison-subheading">Overall Comparison</h4>
                          <p className="comparison-overall">{comparison.overall_comparison}</p>
                        </div>
                      )}
                    </>
                  ) : (
                    <p className="comparison-empty">
                      {comparison.overall_comparison ||
                        'No closely matching coverage from other publishers was found for this event.'}
                    </p>
                  )}
                </div>
              )}
            </section>
          </div>
        )}

        {(!loading || factCheck || factCheckLoading || factCheckError) && (
          <section
            className="analysis-section factcheck-section"
            aria-label="AI Fact Check"
          >
            <div className="analysis-header-row">
              <h3 className="analysis-heading">AI Fact Check</h3>
              {factCheck && !factCheckLoading && (
                <button
                  type="button"
                  className="comparison-refresh-button"
                  onClick={onRecheckFactCheck}
                >
                  Re-check
                </button>
              )}
            </div>

            {!factCheck && !factCheckLoading && !factCheckError && (
              <div className="comparison-prompt-box">
                <p className="comparison-prompt-copy">
                  Extract key verifiable claims from this article and cross-check them against independent reporting. Running a new fact-check uses your Google API key tokens.
                </p>
                <button
                  type="button"
                  className="comparison-trigger-button"
                  onClick={onFactCheck}
                >
                  Fact-Check Claims
                </button>
              </div>
            )}

            {factCheckLoading && (
              <div className="status-banner status-loading" role="status" aria-live="polite">
                {factCheckStatusText || 'Extracting factual claims and checking evidence...'}
              </div>
            )}

            {factCheckError && !factCheckLoading && (
              <div className="status-banner status-error" role="alert">
                <span>{factCheckError}</span>
                <div className="error-actions">
                  {/api key|log in|authentication/i.test(factCheckError) && (
                    <button
                      type="button"
                      className="retry-button"
                      onClick={onOpenApiKeySetup}
                    >
                      {isSignedIn ? 'Add Google API Key' : 'Log in'}
                    </button>
                  )}
                  <button
                    type="button"
                    className="retry-button"
                    onClick={onRetryFactCheck}
                  >
                    Retry Fact Check
                  </button>
                </div>
              </div>
            )}

            {factCheck && !factCheckLoading && (
              <div className="factcheck-content">
                {factCheck.source_context_mode !== 'full_article' && (
                  <p className="analysis-limited-note">
                    {factCheck.source_context_mode === 'mixed'
                      ? 'Partial source depth: full article text was available for some evidence sources while others relied on RSS snippets.'
                      : 'Limited source material: evidence checks relied on RSS snippets because full article extraction was unavailable.'}
                  </p>
                )}

                {factCheck.overall_summary && (
                  <p className="factcheck-overall-summary">{factCheck.overall_summary}</p>
                )}

                {factCheck.coverage_note && (
                  <p className="factcheck-coverage-note">{factCheck.coverage_note}</p>
                )}

                {Array.isArray(factCheck.claims) && factCheck.claims.length > 0 ? (
                  <div className="factcheck-claims-list">
                    {factCheck.claims.map((claim, idx) => (
                      <FactCheckedClaimCard
                        key={(claim && claim.claim_id) || idx}
                        claim={claim}
                      />
                    ))}
                  </div>
                ) : (
                  <p className="comparison-empty">
                    No independently verifiable factual claims were identified in this article.
                  </p>
                )}
              </div>
            )}
          </section>
        )}

        <CoverageDiversitySection article={article} />
        <StoryTimelineSection
          article={article}
          isSignedIn={isSignedIn}
          authToken={authToken}
          onRequireAuth={onOpenApiKeySetup}
        />

        <div className="pane-footer">
          {isMobilePage && (
            <button
              type="button"
              className="pane-back-button"
              onClick={() => onClose()}
            >
              &larr; Back to Home
            </button>
          )}
          {analysis && !loading && (
            <button
              type="button"
              className="reanalyze-button"
              onClick={onReanalyze}
            >
              Re-analyze
            </button>
          )}
          {validLink && (
            <a
              className="visit-article-button"
              href={article.link}
              target="_blank"
              rel="noopener noreferrer"
            >
              Visit article
            </a>
          )}
        </div>
      </div>
    </ContainerTag>
  );
}

function App() {
  const [theme, setTheme] = useState(getInitialTheme);
  const [isMobileView, setIsMobileView] = useState(getInitialIsMobile);
  const [queryInput, setQueryInput] = useState('');
  const [activeQuery, setActiveQuery] = useState('Top Stories');
  const [feedMode, setFeedMode] = useState('homepage');
  const [categories, setCategories] = useState(DEFAULT_CATEGORIES);
  const [activeCategory, setActiveCategory] = useState(DEFAULT_CATEGORY_ID);
  const [skip, setSkip] = useState(0);
  const [articles, setArticles] = useState([]);
  const [totalArticles, setTotalArticles] = useState(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [hasSearched, setHasSearched] = useState(false);
  const [searchRevision, setSearchRevision] = useState(0);
  const [viewMode, setViewMode] = useState(getInitialViewMode);
  const [filters, setFilters] = useState(readFiltersFromUrl);
  const [availablePublishers, setAvailablePublishers] = useState([]);
  const [availableCountries, setAvailableCountries] = useState([]);
  const [correctedQuery, setCorrectedQuery] = useState(null);
  const filtersRef = useRef(filters);
  useEffect(() => {
    filtersRef.current = filters;
  }, [filters]);

  const [selectedArticle, setSelectedArticle] = useState(null);
  const [analysisByKey, setAnalysisByKey] = useState({});
  const [analysisLoading, setAnalysisLoading] = useState(false);
  const [analysisStatusText, setAnalysisStatusText] = useState(null);
  const [analysisError, setAnalysisError] = useState(null);
  const [comparisonByKey, setComparisonByKey] = useState({});
  const [comparisonLoading, setComparisonLoading] = useState(false);
  const [comparisonStatusText, setComparisonStatusText] = useState(null);
  const [comparisonError, setComparisonError] = useState(null);
  const [factCheckByKey, setFactCheckByKey] = useState({});
  const [factCheckLoading, setFactCheckLoading] = useState(false);
  const [factCheckStatusText, setFactCheckStatusText] = useState(null);
  const [factCheckError, setFactCheckError] = useState(null);

  const [briefingOpen, setBriefingOpen] = useState(false);
  const [briefingDuration, setBriefingDuration] = useState('standard');
  const [briefingByDuration, setBriefingByDuration] = useState({});
  const [briefingLoading, setBriefingLoading] = useState(false);
  const [briefingStatusText, setBriefingStatusText] = useState(null);
  const [briefingError, setBriefingError] = useState(null);
  const [ttsState, setTtsState] = useState(() => ({
    supported: isSpeechSynthesisSupported(),
    status: isSpeechSynthesisSupported() ? 'idle' : 'unsupported',
    rate: 1,
    progress: 0,
    elapsedSeconds: 0,
    totalSeconds: 0,
    currentStoryIndex: null,
    currentHeadline: '',
    errorMessage: isSpeechSynthesisSupported()
      ? null
      : 'Browser speech synthesis is unavailable in this environment. You can still read the full briefing script and story summaries below.',
  }));

  const [authToken, setAuthToken] = useState(getInitialToken);
  const [currentUser, setCurrentUser] = useState(null);
  const [googleClientId, setGoogleClientId] = useState(() =>
    (process.env.REACT_APP_GOOGLE_CLIENT_ID || '').trim()
  );
  const [googleAuthBusy, setGoogleAuthBusy] = useState(false);
  const [userMenuOpen, setUserMenuOpen] = useState(false);
  const [authModalMode, setAuthModalMode] = useState(null);
  const [pendingApiKeyAfterAuth, setPendingApiKeyAfterAuth] = useState(false);
  const [showApiKeyForm, setShowApiKeyForm] = useState(false);
  const [apiKeyInput, setApiKeyInput] = useState('');
  const [apiKeySaving, setApiKeySaving] = useState(false);
  const [apiKeyStatus, setApiKeyStatus] = useState(null);
  const [apiKeyError, setApiKeyError] = useState(null);

  const abortControllerRef = useRef(null);
  const categoryCacheRef = useRef({});
  const analysisAbortRef = useRef(null);
  const activeAnalysisKeyRef = useRef(null);
  const comparisonAbortRef = useRef(null);
  const activeComparisonKeyRef = useRef(null);
  const factCheckAbortRef = useRef(null);
  const activeFactCheckKeyRef = useRef(null);
  const briefingAbortRef = useRef(null);
  const activeBriefingDurationRef = useRef(null);
  const ttsPlayerRef = useRef(null);
  const userMenuRef = useRef(null);
  const skipNextAuthFetchRef = useRef(false);
  const mobileFeedScrollYRef = useRef(0);
  const restoreMobileScrollRef = useRef(false);
  const pushedMobileHistoryRef = useRef(false);
  const selectedArticleRef = useRef(selectedArticle);
  const isMobileViewRef = useRef(isMobileView);
  selectedArticleRef.current = selectedArticle;
  isMobileViewRef.current = isMobileView;

  useEffect(() => {
    if (typeof window === 'undefined') {
      return undefined;
    }
    if (typeof window.matchMedia === 'function') {
      const mediaQuery = window.matchMedia(MOBILE_ARTICLE_PAGE_QUERY);
      const syncViewport = (event) => {
        setIsMobileView(Boolean(event.matches));
      };
      setIsMobileView(Boolean(mediaQuery.matches));
      if (typeof mediaQuery.addEventListener === 'function') {
        mediaQuery.addEventListener('change', syncViewport);
        return () => mediaQuery.removeEventListener('change', syncViewport);
      }
      if (typeof mediaQuery.addListener === 'function') {
        mediaQuery.addListener(syncViewport);
        return () => mediaQuery.removeListener(syncViewport);
      }
      return undefined;
    }
    function handleResize() {
      setIsMobileView(window.innerWidth <= 768);
    }
    window.addEventListener('resize', handleResize);
    return () => window.removeEventListener('resize', handleResize);
  }, []);

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme);
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, theme);
    } catch (err) {
      // Ignore storage access errors.
    }
  }, [theme]);

  useEffect(() => {
    if (!authToken) {
      setCurrentUser(null);
      return undefined;
    }

    if (skipNextAuthFetchRef.current) {
      skipNextAuthFetchRef.current = false;
      return undefined;
    }

    const controller = new AbortController();
    fetchCurrentUser({ token: authToken, signal: controller.signal })
      .then((user) => {
        if (!controller.signal.aborted) {
          setCurrentUser(user);
        }
      })
      .catch((err) => {
        if (err && err.name === 'AbortError') {
          return;
        }
        if (err && err.status === 401) {
          setAuthToken('');
          setCurrentUser(null);
          try {
            window.localStorage.removeItem(TOKEN_STORAGE_KEY);
          } catch (storageErr) {
            // Ignore storage access errors.
          }
        }
      });

    return () => controller.abort();
  }, [authToken]);

  useEffect(() => {
    if (googleClientId) {
      // Preload GSI so clicking "Continue with Google" opens the popup synchronously inside the gesture.
      loadGoogleIdentityScript().catch(() => {});
      return undefined;
    }
    const controller = new AbortController();
    fetchAuthConfig({ signal: controller.signal })
      .then((cfg) => {
        if (
          !controller.signal.aborted &&
          cfg &&
          typeof cfg.google_client_id === 'string' &&
          cfg.google_client_id.trim()
        ) {
          setGoogleClientId(cfg.google_client_id.trim());
        }
      })
      .catch(() => {
        // Non-fatal if /auth/config is unavailable in test mocks or offline mode.
      });
    return () => controller.abort();
  }, [googleClientId]);

  useEffect(() => {
    if (!userMenuOpen) {
      return undefined;
    }
    function handleOutsideClick(event) {
      if (userMenuRef.current && !userMenuRef.current.contains(event.target)) {
        setUserMenuOpen(false);
      }
    }
    function handleKeyDown(event) {
      if (event.key === 'Escape') {
        setUserMenuOpen(false);
      }
    }
    document.addEventListener('mousedown', handleOutsideClick);
    window.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('mousedown', handleOutsideClick);
      window.removeEventListener('keydown', handleKeyDown);
    };
  }, [userMenuOpen]);

  useEffect(() => {
    const activeBriefing = briefingByDuration[briefingDuration] || null;
    const isBriefingActive = Boolean(
      briefingOpen &&
        !briefingLoading &&
        !authModalMode &&
        ttsState.supported &&
        activeBriefing &&
        activeBriefing.status === 'completed' &&
        Boolean(activeBriefing.script)
    );
    if (!isBriefingActive) {
      return undefined;
    }

    function handleSpaceToggle(event) {
      if (event.repeat || event.ctrlKey || event.metaKey || event.altKey) {
        return;
      }
      if (event.code !== 'Space' && event.key !== ' ') {
        return;
      }
      const target = event.target;
      if (target && typeof target.closest === 'function') {
        const interactiveSelector =
          'input, textarea, select, button, a, summary, [contenteditable="true"], [role="button"], [role="menuitem"]';
        if (target.closest(interactiveSelector)) {
          return;
        }
      }
      if (!ttsPlayerRef.current) {
        return;
      }
      event.preventDefault();
      if (ttsState.status === 'playing') {
        ttsPlayerRef.current.pause();
      } else {
        ttsPlayerRef.current.play();
      }
    }

    window.addEventListener('keydown', handleSpaceToggle);
    return () => {
      window.removeEventListener('keydown', handleSpaceToggle);
    };
  }, [
    authModalMode,
    briefingByDuration,
    briefingDuration,
    briefingLoading,
    briefingOpen,
    ttsState.status,
    ttsState.supported,
  ]);

  useEffect(() => {
    const player = createTtsBriefingPlayer({
      onStateChange: (nextState) => setTtsState(nextState),
    });
    ttsPlayerRef.current = player;

    return () => {
      if (abortControllerRef.current) {
        abortControllerRef.current.abort();
      }
      if (analysisAbortRef.current) {
        analysisAbortRef.current.abort();
      }
      if (comparisonAbortRef.current) {
        comparisonAbortRef.current.abort();
      }
      if (factCheckAbortRef.current) {
        factCheckAbortRef.current.abort();
      }
      if (briefingAbortRef.current) {
        briefingAbortRef.current.abort();
      }
      player.destroy();
      ttsPlayerRef.current = null;
    };
  }, []);

  const articlesRef = useRef(articles);
  articlesRef.current = articles;
  const failedImageLinksRef = useRef(new Set());

  useEffect(() => {
    failedImageLinksRef.current = new Set();

    const hasInitialMissing = articlesRef.current.some(
      (article) =>
        !extractArticleImage(article) && (article.id != null || article.link)
    );
    if (!hasInitialMissing) {
      return undefined;
    }

    const controller = new AbortController();
    let stopped = false;
    let timers = [];

    function stopPolling() {
      if (stopped) {
        return;
      }
      stopped = true;
      timers.forEach((timerId) => clearTimeout(timerId));
      controller.abort();
    }

    async function runPollTick() {
      if (stopped || controller.signal.aborted) {
        return;
      }

      const pendingItems = articlesRef.current.filter((article) => {
        if (extractArticleImage(article)) {
          return false;
        }
        const link = typeof article.link === 'string' ? article.link.trim() : '';
        if (link && failedImageLinksRef.current.has(link)) {
          return false;
        }
        return article.id != null || Boolean(link);
      });
      if (pendingItems.length === 0) {
        stopPolling();
        return;
      }

      const ids = pendingItems
        .map((article) => article.id)
        .filter((id) => id != null);
      const links = pendingItems
        .map((article) =>
          typeof article.link === 'string' ? article.link.trim() : ''
        )
        .filter(Boolean);

      try {
        const data = await fetchArticleImages({
          ids,
          links,
          signal: controller.signal,
        });
        if (stopped || controller.signal.aborted) {
          return;
        }

        const imageById = data && data.images ? data.images : {};
        const imageByLink =
          data && data.images_by_link ? data.images_by_link : {};
        if (Array.isArray(data && data.failed_links)) {
          data.failed_links.forEach((failedLink) => {
            if (typeof failedLink === 'string' && failedLink.trim()) {
              failedImageLinksRef.current.add(failedLink.trim());
            }
          });
        }

        if (
          Object.keys(imageById).length > 0 ||
          Object.keys(imageByLink).length > 0
        ) {
          setArticles((prev) =>
            prev.map((item) => {
              if (item.img_url) {
                return item;
              }
              const nextUrl =
                (item.id != null && imageById[item.id]) ||
                (item.link && imageByLink[item.link]);
              return nextUrl ? { ...item, img_url: nextUrl } : item;
            })
          );
          setSelectedArticle((prev) => {
            if (!prev || prev.img_url) {
              return prev;
            }
            const nextUrl =
              (prev.id != null && imageById[prev.id]) ||
              (prev.link && imageByLink[prev.link]);
            return nextUrl ? { ...prev, img_url: nextUrl } : prev;
          });
        }

        const allResolvedNow = pendingItems.every((item) => {
          const link = typeof item.link === 'string' ? item.link.trim() : '';
          return (
            (item.id != null && Boolean(imageById[item.id])) ||
            (link && Boolean(imageByLink[link]))
          );
        });
        if (allResolvedNow) {
          stopPolling();
          return;
        }

        if (Array.isArray(data && data.pending_links)) {
          const stillPendingSet = new Set(data.pending_links);
          const anyStillPending = pendingItems.some((item) => {
            const link = typeof item.link === 'string' ? item.link.trim() : '';
            const resolvedNow =
              (item.id != null && Boolean(imageById[item.id])) ||
              (link && Boolean(imageByLink[link]));
            return !resolvedNow && link && stillPendingSet.has(link);
          });
          if (!anyStillPending) {
            stopPolling();
          }
        }
      } catch (err) {
        // Ignore background poll cancellation/transient failures until deadline.
      }
    }

    timers = IMAGE_POLL_DELAYS_MS.map((delayMs) =>
      setTimeout(runPollTick, delayMs)
    );

    return () => {
      stopPolling();
    };
  }, [searchRevision]);

  const runHomepageFeed = useCallback(async (nextSkip = 0, filterOverride = null) => {
    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
    }
    const controller = new AbortController();
    abortControllerRef.current = controller;
    const activeFilters = filterOverride || filtersRef.current || DEFAULT_FILTERS;

    setLoading(true);
    setError(null);
    setFeedMode('homepage');
    setActiveCategory(DEFAULT_CATEGORY_ID);
    setActiveQuery('Top Stories');
    setSkip(nextSkip);
    setCorrectedQuery(null);
    setSelectedArticle(null);
    setAnalysisLoading(false);
    setAnalysisStatusText(null);
    setAnalysisError(null);
    activeAnalysisKeyRef.current = null;
    syncFeedUrl({ mode: 'homepage', skip: nextSkip, filters: activeFilters });

    try {
      const data = await fetchHomepageFeed({
        skip: nextSkip,
        limit: PAGE_SIZE,
        filters: activeFilters,
        signal: controller.signal,
      });

      if (controller.signal.aborted) {
        return;
      }

      setArticles(Array.isArray(data.articles) ? data.articles : []);
      setTotalArticles(typeof data.total_articles === 'number' ? data.total_articles : 0);
      setSkip(typeof data.skip === 'number' ? data.skip : nextSkip);
      if (Array.isArray(data.available_publishers)) {
        setAvailablePublishers(data.available_publishers);
      }
      if (Array.isArray(data.available_countries)) {
        setAvailableCountries(data.available_countries);
      }
      setHasSearched(true);
      setSearchRevision((prev) => prev + 1);
    } catch (err) {
      if (err && err.name === 'AbortError') {
        return;
      }
      setError(err && err.message ? err.message : 'Failed to load homepage news.');
      setHasSearched(true);
    } finally {
      if (abortControllerRef.current === controller) {
        setLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search || '');
    const initialCat = (params.get('category') || '').trim().toLowerCase();
    const initialQuery = (params.get('q') || '').trim();
    const initialSkip = Math.max(0, Number.parseInt(params.get('skip') || '0', 10) || 0);
    const initialFilters = readFiltersFromUrl();

    if (initialQuery) {
      setQueryInput(initialQuery);
      runSearch(initialQuery, initialSkip, initialFilters);
    } else if (initialCat && initialCat !== DEFAULT_CATEGORY_ID) {
      runCategoryFeed(initialCat, initialSkip, { filterOverride: initialFilters });
    } else {
      runHomepageFeed(initialSkip, initialFilters);
    }
    const catController = new AbortController();
    fetchCategories({ signal: catController.signal })
      .then((data) => {
        if (
          !catController.signal.aborted &&
          data &&
          Array.isArray(data.categories) &&
          data.categories.length > 0
        ) {
          setCategories([{ id: DEFAULT_CATEGORY_ID, name: 'Latest' }, ...data.categories]);
        }
      })
      .catch(() => {
        // Keep built-in category registry if metadata fetch fails or aborts.
      });
    return () => catController.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runHomepageFeed]);

  async function runCategoryFeed(
    categoryId,
    nextSkip = 0,
    { force = false, filterOverride = null } = {}
  ) {
    const activeFilters = filterOverride || filtersRef.current || DEFAULT_FILTERS;
    if (!categoryId || categoryId === DEFAULT_CATEGORY_ID) {
      runHomepageFeed(nextSkip, activeFilters);
      return;
    }

    const matchedCategory = categories.find((c) => c.id === categoryId);
    const displayName = (matchedCategory && matchedCategory.name) || categoryId;

    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
    }
    const controller = new AbortController();
    abortControllerRef.current = controller;

    setError(null);
    setFeedMode('category');
    setActiveCategory(categoryId);
    setActiveQuery(displayName);
    setSkip(nextSkip);
    setCorrectedQuery(null);
    setSelectedArticle(null);
    setAnalysisLoading(false);
    setAnalysisStatusText(null);
    setAnalysisError(null);
    activeAnalysisKeyRef.current = null;
    syncFeedUrl({ mode: 'category', category: categoryId, skip: nextSkip, filters: activeFilters });

    const hasCustomFilters = Boolean(
      (activeFilters.publishers && activeFilters.publishers.length > 0) ||
        activeFilters.country ||
        activeFilters.dateRange ||
        activeFilters.hasImage ||
        activeFilters.hasAnalysis ||
        (activeFilters.sort && activeFilters.sort !== 'newest')
    );
    const cacheKey = `${categoryId}:${nextSkip}:newest`;
    const cachedEntry = !force && !hasCustomFilters ? categoryCacheRef.current[cacheKey] : null;
    if (
      cachedEntry &&
      Date.now() - cachedEntry.fetchedAt < CATEGORY_CLIENT_CACHE_TTL_MS
    ) {
      const cachedData = cachedEntry.data;
      setLoading(false);
      setArticles(Array.isArray(cachedData.articles) ? cachedData.articles : []);
      setTotalArticles(
        typeof cachedData.total_articles === 'number' ? cachedData.total_articles : 0
      );
      setSkip(typeof cachedData.skip === 'number' ? cachedData.skip : nextSkip);
      if (Array.isArray(cachedData.available_publishers)) {
        setAvailablePublishers(cachedData.available_publishers);
      }
      if (Array.isArray(cachedData.available_countries)) {
        setAvailableCountries(cachedData.available_countries);
      }
      setHasSearched(true);
      setSearchRevision((prev) => prev + 1);
      return;
    }

    setLoading(true);
    try {
      const data = await fetchCategoryArticles({
        category: categoryId,
        skip: nextSkip,
        limit: PAGE_SIZE,
        filters: activeFilters,
        signal: controller.signal,
      });

      if (controller.signal.aborted) {
        return;
      }

      if (!hasCustomFilters && data && Array.isArray(data.articles)) {
        categoryCacheRef.current[cacheKey] = {
          data,
          fetchedAt: Date.now(),
        };
      }

      setArticles(Array.isArray(data.articles) ? data.articles : []);
      setTotalArticles(typeof data.total_articles === 'number' ? data.total_articles : 0);
      setSkip(typeof data.skip === 'number' ? data.skip : nextSkip);
      if (Array.isArray(data.available_publishers)) {
        setAvailablePublishers(data.available_publishers);
      }
      if (Array.isArray(data.available_countries)) {
        setAvailableCountries(data.available_countries);
      }
      setHasSearched(true);
      setSearchRevision((prev) => prev + 1);
    } catch (err) {
      if (err && err.name === 'AbortError') {
        return;
      }
      setError(
        err && err.message ? err.message : `Failed to load ${displayName} news.`
      );
      setHasSearched(true);
    } finally {
      if (abortControllerRef.current === controller) {
        setLoading(false);
      }
    }
  }

  async function runSearch(searchQuery, nextSkip, filterOverride = null) {
    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
    }
    const controller = new AbortController();
    abortControllerRef.current = controller;
    const activeFilters = filterOverride || filtersRef.current || DEFAULT_FILTERS;

    setLoading(true);
    setError(null);
    setFeedMode('search');
    setActiveCategory(null);
    setActiveQuery(searchQuery);
    setSkip(nextSkip);
    setCorrectedQuery(null);
    setSelectedArticle(null);
    setAnalysisLoading(false);
    setAnalysisStatusText(null);
    setAnalysisError(null);
    activeAnalysisKeyRef.current = null;
    syncFeedUrl({ mode: 'search', query: searchQuery, skip: nextSkip, filters: activeFilters });

    try {
      const data = await searchArticles({
        query: searchQuery,
        skip: nextSkip,
        limit: PAGE_SIZE,
        filters: activeFilters,
        signal: controller.signal,
      });

      if (controller.signal.aborted) {
        return;
      }

      setArticles(Array.isArray(data.articles) ? data.articles : []);
      setTotalArticles(typeof data.total_articles === 'number' ? data.total_articles : 0);
      setSkip(typeof data.skip === 'number' ? data.skip : nextSkip);
      if (Array.isArray(data.available_publishers)) {
        setAvailablePublishers(data.available_publishers);
      }
      if (Array.isArray(data.available_countries)) {
        setAvailableCountries(data.available_countries);
      }
      setCorrectedQuery(
        typeof data.corrected_query === 'string' && data.corrected_query.trim()
          ? data.corrected_query.trim()
          : null
      );
      setHasSearched(true);
      setSearchRevision((prev) => prev + 1);
    } catch (err) {
      if (err && err.name === 'AbortError') {
        return;
      }
      setError(err && err.message ? err.message : 'Failed to fetch news articles.');
      setHasSearched(true);
    } finally {
      if (abortControllerRef.current === controller) {
        setLoading(false);
      }
    }
  }

  function handleViewModeChange(nextMode) {
    if (!ALLOWED_VIEW_MODES.includes(nextMode)) {
      return;
    }
    setViewMode(nextMode);
    try {
      window.localStorage.setItem(VIEW_MODE_STORAGE_KEY, nextMode);
    } catch (err) {
      // Ignore storage write errors.
    }
  }

  function handleFiltersChange(nextFilters) {
    setFilters(nextFilters);
    filtersRef.current = nextFilters;
    if (feedMode === 'category' && activeCategory) {
      runCategoryFeed(activeCategory, 0, { filterOverride: nextFilters });
    } else if (feedMode === 'search' && activeQuery) {
      runSearch(activeQuery, 0, nextFilters);
    } else {
      runHomepageFeed(0, nextFilters);
    }
  }

  function handleResetFilters() {
    handleFiltersChange({ ...DEFAULT_FILTERS });
  }

  async function loadArticleAnalysis(
    article,
    { force = false, userOverride = null, tokenOverride = null } = {}
  ) {
    const articleKey = getArticleKey(article);
    if (!article || !articleKey) {
      return;
    }

    const effectiveUser = userOverride || currentUser;
    const effectiveToken = tokenOverride || authToken;

    if (!force && analysisByKey[articleKey] && analysisByKey[articleKey].status === 'completed') {
      setAnalysisError(null);
      setAnalysisLoading(false);
      setAnalysisStatusText(null);
      return;
    }

    if (!effectiveToken || !effectiveUser) {
      if (analysisAbortRef.current) {
        analysisAbortRef.current.abort();
      }
      activeAnalysisKeyRef.current = null;
      setAnalysisLoading(false);
      setAnalysisStatusText(null);
      setAnalysisError('Please log in to view or generate AI analysis.');
      return;
    }

    if (!force && activeAnalysisKeyRef.current === articleKey && analysisLoading) {
      return;
    }

    if (analysisAbortRef.current) {
      analysisAbortRef.current.abort();
    }
    const controller = new AbortController();
    analysisAbortRef.current = controller;
    activeAnalysisKeyRef.current = articleKey;

    setAnalysisLoading(true);
    setAnalysisError(null);
    setAnalysisStatusText('Checking saved analysis...');

    try {
      let result = await analyzeArticle({
        article,
        articleId: article.id,
        force,
        token: effectiveToken,
        signal: controller.signal,
      });

      if (controller.signal.aborted) {
        return;
      }

      if (result && result.article_id != null && article.id == null) {
        const assignedId = result.article_id;
        setArticles((prev) =>
          prev.map((item) =>
            getArticleKey(item) === articleKey && item.id == null
              ? { ...item, id: assignedId }
              : item
          )
        );
        setSelectedArticle((prev) =>
          prev && getArticleKey(prev) === articleKey && prev.id == null
            ? { ...prev, id: assignedId }
            : prev
        );
      }

      if (result && result.status === 'pending') {
        setAnalysisStatusText('Extracting article & generating AI analysis...');
        const targetId = result.article_id ?? article.id;
        let attempts = 0;
        while (
          result &&
          result.status === 'pending' &&
          targetId != null &&
          attempts < MAX_ANALYSIS_POLL_ATTEMPTS
        ) {
          attempts += 1;
          await waitWithAbort(ANALYSIS_POLL_INTERVAL_MS, controller.signal);
          result = await fetchArticleAnalysis({
            articleId: targetId,
            token: effectiveToken,
            signal: controller.signal,
          });
          if (controller.signal.aborted) {
            return;
          }
        }
      }

      if (!result || result.status === 'pending') {
        setAnalysisError('AI analysis is taking longer than expected. Click Retry to check again.');
        return;
      }

      if (result.status === 'failed') {
        setAnalysisError(result.error_message || 'Failed to generate AI analysis.');
        return;
      }

      setAnalysisByKey((prev) => ({ ...prev, [articleKey]: result }));
    } catch (err) {
      if (err && err.name === 'AbortError') {
        return;
      }
      if (err && err.status === 401) {
        handleLogout();
        setAnalysisError('Your session expired. Please log in again.');
        return;
      }
      setAnalysisError(
        err && err.message ? err.message : 'Failed to generate AI analysis.'
      );
    } finally {
      if (analysisAbortRef.current === controller) {
        activeAnalysisKeyRef.current = null;
        setAnalysisLoading(false);
        setAnalysisStatusText(null);
      }
    }
  }

  async function loadArticleComparison(
    article,
    { force = false, userOverride = null, tokenOverride = null } = {}
  ) {
    const articleKey = getArticleKey(article);
    if (!article || !articleKey) {
      return;
    }

    const effectiveUser = userOverride || currentUser;
    const effectiveToken = tokenOverride || authToken;

    if (!force && comparisonByKey[articleKey] && comparisonByKey[articleKey].status === 'completed') {
      setComparisonError(null);
      setComparisonLoading(false);
      setComparisonStatusText(null);
      return;
    }

    if (!effectiveToken || !effectiveUser) {
      return;
    }

    if (!force && activeComparisonKeyRef.current === articleKey && comparisonLoading) {
      return;
    }

    if (comparisonAbortRef.current) {
      comparisonAbortRef.current.abort();
    }
    const controller = new AbortController();
    comparisonAbortRef.current = controller;
    activeComparisonKeyRef.current = articleKey;

    setComparisonLoading(true);
    setComparisonError(null);
    setComparisonStatusText('Discovering how other publishers cover this event...');

    try {
      let result = await compareArticle({
        article,
        articleId: article.id,
        force,
        token: effectiveToken,
        signal: controller.signal,
      });

      if (controller.signal.aborted) {
        return;
      }
      if (!result || typeof result.status !== 'string') {
        return;
      }

      if (result.status === 'pending') {
        setComparisonStatusText('Comparing facts, headlines, and framing across publishers...');
        const targetId = result.article_id ?? article.id;
        let attempts = 0;
        while (
          result &&
          result.status === 'pending' &&
          targetId != null &&
          attempts < MAX_ANALYSIS_POLL_ATTEMPTS
        ) {
          attempts += 1;
          await waitWithAbort(ANALYSIS_POLL_INTERVAL_MS, controller.signal);
          result = await fetchArticleComparison({
            articleId: targetId,
            token: effectiveToken,
            signal: controller.signal,
          });
          if (controller.signal.aborted) {
            return;
          }
        }
      }

      if (!result || result.status === 'pending') {
        setComparisonError(
          'Cross-publisher comparison is taking longer than expected. Click Retry Comparison.'
        );
        return;
      }

      if (result.status === 'failed') {
        setComparisonError(
          result.error_message || 'Failed to generate cross-publisher comparison.'
        );
        return;
      }

      setComparisonByKey((prev) => ({ ...prev, [articleKey]: result }));
    } catch (err) {
      if (err && err.name === 'AbortError') {
        return;
      }
      if (err && err.status === 401) {
        return;
      }
      setComparisonError(
        err && err.message ? err.message : 'Failed to generate cross-publisher comparison.'
      );
    } finally {
      if (comparisonAbortRef.current === controller) {
        activeComparisonKeyRef.current = null;
        setComparisonLoading(false);
        setComparisonStatusText(null);
      }
    }
  }

  async function loadArticleFactCheck(
    article,
    { force = false, userOverride = null, tokenOverride = null } = {}
  ) {
    if (!article) {
      return;
    }

    const articleKey = getArticleKey(article);
    if (!articleKey) {
      return;
    }

    const effectiveUser = userOverride || currentUser;
    const effectiveToken = tokenOverride || authToken;

    if (!force && factCheckByKey[articleKey] && factCheckByKey[articleKey].status === 'completed') {
      setFactCheckError(null);
      setFactCheckLoading(false);
      setFactCheckStatusText(null);
      return;
    }

    if (!effectiveToken || !effectiveUser) {
      setFactCheckError('Please log in to run AI fact-checking.');
      return;
    }

    if (!force && activeFactCheckKeyRef.current === articleKey && factCheckLoading) {
      return;
    }

    if (factCheckAbortRef.current) {
      factCheckAbortRef.current.abort();
    }
    const controller = new AbortController();
    factCheckAbortRef.current = controller;
    activeFactCheckKeyRef.current = articleKey;

    setFactCheckLoading(true);
    setFactCheckError(null);
    setFactCheckStatusText('Extracting verifiable claims from this article...');

    try {
      let result = await factCheckArticle({
        article,
        articleId: article.id,
        force,
        token: effectiveToken,
        signal: controller.signal,
      });

      if (controller.signal.aborted) {
        return;
      }
      if (!result || typeof result.status !== 'string') {
        return;
      }

      if (result.status === 'pending') {
        setFactCheckStatusText('Searching independent reporting and checking claims...');
        const targetId = result.article_id ?? article.id;
        let attempts = 0;
        while (
          result &&
          result.status === 'pending' &&
          targetId != null &&
          attempts < MAX_ANALYSIS_POLL_ATTEMPTS
        ) {
          attempts += 1;
          await waitWithAbort(ANALYSIS_POLL_INTERVAL_MS, controller.signal);
          result = await fetchArticleFactCheck({
            articleId: targetId,
            token: effectiveToken,
            signal: controller.signal,
          });
          if (controller.signal.aborted) {
            return;
          }
        }
      }

      if (!result || result.status === 'pending') {
        setFactCheckError(
          'AI fact-checking is taking longer than expected. Click Retry Fact Check.'
        );
        return;
      }

      if (result.status === 'failed') {
        setFactCheckError(result.error_message || 'Failed to generate AI fact-check.');
        return;
      }

      setFactCheckByKey((prev) => ({ ...prev, [articleKey]: result }));
    } catch (err) {
      if (err && err.name === 'AbortError') {
        return;
      }
      if (err && err.status === 401) {
        setFactCheckError('Session expired. Please log in to run AI fact-checking.');
        return;
      }
      setFactCheckError(
        err && err.message ? err.message : 'Failed to generate AI fact-check.'
      );
    } finally {
      if (factCheckAbortRef.current === controller) {
        activeFactCheckKeyRef.current = null;
        setFactCheckLoading(false);
        setFactCheckStatusText(null);
      }
    }
  }

  async function fetchCachedBriefingForDuration(
    targetDuration,
    { tokenOverride = null, userOverride = null } = {}
  ) {
    const effectiveToken = tokenOverride || authToken;
    const effectiveUser = userOverride || currentUser;
    if (!effectiveToken || !effectiveUser) {
      return;
    }

    if (briefingByDuration[targetDuration] && briefingByDuration[targetDuration].status === 'completed') {
      if (ttsPlayerRef.current) {
        ttsPlayerRef.current.load(briefingByDuration[targetDuration]);
      }
      return;
    }

    if (briefingAbortRef.current) {
      briefingAbortRef.current.abort();
    }
    const controller = new AbortController();
    briefingAbortRef.current = controller;
    activeBriefingDurationRef.current = targetDuration;
    setBriefingLoading(true);
    setBriefingError(null);
    setBriefingStatusText('Checking for today’s saved daily briefing...');

    try {
      const latest = await fetchLatestAudioBriefing({
        durationType: targetDuration,
        token: effectiveToken,
        signal: controller.signal,
      });
      if (controller.signal.aborted) {
        return;
      }
      if (latest && latest.status === 'completed') {
        setBriefingByDuration((prev) => ({ ...prev, [targetDuration]: latest }));
        if (ttsPlayerRef.current) {
          ttsPlayerRef.current.load(latest);
        }
      } else if (latest && latest.status === 'pending' && latest.id != null) {
        await pollPendingBriefing(latest.id, targetDuration, effectiveToken, controller);
      } else if (latest && latest.status === 'failed') {
        setBriefingError(latest.error_message || 'Previous briefing generation failed.');
      }
    } catch (err) {
      if (err && (err.name === 'AbortError' || err.status === 404)) {
        return;
      }
      if (err && err.status === 401) {
        setBriefingError('Session expired. Please log in to access daily briefings.');
        return;
      }
      setBriefingError(err && err.message ? err.message : 'Unable to load daily briefing.');
    } finally {
      if (briefingAbortRef.current === controller) {
        activeBriefingDurationRef.current = null;
        setBriefingLoading(false);
        setBriefingStatusText(null);
      }
    }
  }

  async function pollPendingBriefing(briefingId, targetDuration, effectiveToken, controller) {
    let result = { id: briefingId, status: 'pending' };
    let attempts = 0;
    setBriefingStatusText('Writing and preparing your daily news briefing...');
    while (
      result &&
      result.status === 'pending' &&
      attempts < MAX_ANALYSIS_POLL_ATTEMPTS
    ) {
      attempts += 1;
      await waitWithAbort(ANALYSIS_POLL_INTERVAL_MS, controller.signal);
      result = await fetchAudioBriefingById({
        briefingId,
        token: effectiveToken,
        signal: controller.signal,
      });
      if (controller.signal.aborted) {
        return;
      }
    }

    if (!result || result.status === 'pending') {
      setBriefingError('Briefing generation is taking longer than expected. Click Retry.');
      return;
    }
    if (result.status === 'failed') {
      setBriefingError(result.error_message || 'Failed to generate daily audio briefing.');
      return;
    }

    setBriefingByDuration((prev) => ({ ...prev, [targetDuration]: result }));
    if (ttsPlayerRef.current) {
      ttsPlayerRef.current.load(result);
    }
  }

  async function loadDailyBriefing(
    targetDuration = briefingDuration,
    { force = false, tokenOverride = null, userOverride = null } = {}
  ) {
    const effectiveToken = tokenOverride || authToken;
    const effectiveUser = userOverride || currentUser;

    if (!effectiveToken || !effectiveUser) {
      setBriefingError('Please log in to generate a daily audio briefing.');
      return;
    }

    if (!force && activeBriefingDurationRef.current === targetDuration && briefingLoading) {
      return;
    }

    if (ttsPlayerRef.current) {
      ttsPlayerRef.current.stop();
    }

    if (briefingAbortRef.current) {
      briefingAbortRef.current.abort();
    }
    const controller = new AbortController();
    briefingAbortRef.current = controller;
    activeBriefingDurationRef.current = targetDuration;

    setBriefingLoading(true);
    setBriefingError(null);
    setBriefingStatusText('Selecting today’s top stories & preparing briefing...');

    try {
      const initial = await generateAudioBriefing({
        durationType: targetDuration,
        force,
        token: effectiveToken,
        signal: controller.signal,
      });
      if (controller.signal.aborted) {
        return;
      }
      if (!initial || typeof initial.status !== 'string') {
        return;
      }
      if (initial.status === 'pending' && initial.id != null) {
        await pollPendingBriefing(initial.id, targetDuration, effectiveToken, controller);
        return;
      }
      if (initial.status === 'failed') {
        setBriefingError(initial.error_message || 'Failed to generate daily audio briefing.');
        return;
      }

      setBriefingByDuration((prev) => ({ ...prev, [targetDuration]: initial }));
      if (ttsPlayerRef.current) {
        ttsPlayerRef.current.load(initial);
      }
    } catch (err) {
      if (err && err.name === 'AbortError') {
        return;
      }
      if (err && err.status === 401) {
        setBriefingError('Session expired. Please log in to generate a daily briefing.');
        return;
      }
      setBriefingError(
        err && err.message ? err.message : 'Failed to generate daily audio briefing.'
      );
    } finally {
      if (briefingAbortRef.current === controller) {
        activeBriefingDurationRef.current = null;
        setBriefingLoading(false);
        setBriefingStatusText(null);
      }
    }
  }

  function handleToggleBriefing() {
    if (briefingOpen) {
      handleCloseBriefing();
      return;
    }
    setBriefingOpen(true);
    setBriefingError(null);
    if (currentUser && authToken) {
      fetchCachedBriefingForDuration(briefingDuration);
    }
  }

  function handleCloseBriefing() {
    if (briefingAbortRef.current) {
      briefingAbortRef.current.abort();
    }
    if (ttsPlayerRef.current) {
      ttsPlayerRef.current.stop();
    }
    activeBriefingDurationRef.current = null;
    setBriefingLoading(false);
    setBriefingStatusText(null);
    setBriefingError(null);
    setBriefingOpen(false);
  }

  function handleSelectBriefingDuration(nextDuration) {
    if (nextDuration === briefingDuration) {
      return;
    }
    if (ttsPlayerRef.current) {
      ttsPlayerRef.current.stop();
    }
    setBriefingDuration(nextDuration);
    setBriefingError(null);
    const cachedBriefing = briefingByDuration[nextDuration];
    if (cachedBriefing && cachedBriefing.status === 'completed') {
      if (ttsPlayerRef.current) {
        ttsPlayerRef.current.load(cachedBriefing);
      }
    } else if (currentUser && authToken) {
      fetchCachedBriefingForDuration(nextDuration);
    }
  }

  function handlePlayPauseBriefing() {
    if (!ttsPlayerRef.current) {
      return;
    }
    if (ttsState.status === 'playing') {
      ttsPlayerRef.current.pause();
    } else {
      ttsPlayerRef.current.play();
    }
  }

  function handleRestartBriefing() {
    if (ttsPlayerRef.current) {
      ttsPlayerRef.current.restart();
    }
  }

  function handleChangeBriefingRate(nextRate) {
    if (ttsPlayerRef.current) {
      ttsPlayerRef.current.setRate(nextRate);
    }
  }

  function handleChangeBriefingVoice(voiceId) {
    if (ttsPlayerRef.current) {
      ttsPlayerRef.current.setVoice(voiceId);
    }
  }

  function handleJumpToBriefingStory(storyIndex) {
    if (ttsPlayerRef.current) {
      ttsPlayerRef.current.jumpToStory(storyIndex);
    }
  }

  function handleSeekBriefing(ratio) {
    if (ttsPlayerRef.current) {
      ttsPlayerRef.current.seekToProgress(ratio);
    }
  }

  function handleNavigateToBriefingStory(story) {
    if (!story) {
      return;
    }
    const matchingFeedArticle = articles.find(
      (a) => getArticleKey(a) === getArticleKey(story)
    );
    const targetArticle = matchingFeedArticle || {
      id: null,
      title: story.title,
      link: story.link,
      published: story.published,
      content: story.summary || '',
      img_url: story.img_url || null,
      source: story.source || null,
    };
    // Intentionally keep TTS playback running cleanly if active while opening article analysis!
    handleSelectArticle(targetArticle);
  }

  function handleSelectArticle(article) {
    const isSameArticle =
      selectedArticle && getArticleKey(selectedArticle) === getArticleKey(article);
    if (isSameArticle && activeAnalysisKeyRef.current === getArticleKey(article)) {
      return;
    }
    if (comparisonAbortRef.current) {
      comparisonAbortRef.current.abort();
    }
    if (factCheckAbortRef.current) {
      factCheckAbortRef.current.abort();
    }
    activeComparisonKeyRef.current = null;
    activeFactCheckKeyRef.current = null;
    setComparisonLoading(false);
    setComparisonStatusText(null);
    setComparisonError(null);
    setFactCheckLoading(false);
    setFactCheckStatusText(null);
    setFactCheckError(null);
    if (isMobileViewRef.current) {
      if (!selectedArticleRef.current) {
        mobileFeedScrollYRef.current =
          typeof window !== 'undefined' && typeof window.scrollY === 'number'
            ? window.scrollY
            : 0;
        if (
          typeof window !== 'undefined' &&
          window.history &&
          typeof window.history.pushState === 'function'
        ) {
          try {
            window.history.pushState(
              { newsUnbiasedArticleKey: getArticleKey(article) },
              ''
            );
            pushedMobileHistoryRef.current = true;
          } catch (err) {
            // Ignore history restrictions in constrained environments.
          }
        }
      }
      if (typeof window !== 'undefined' && typeof window.scrollTo === 'function') {
        try {
          window.scrollTo(0, 0);
        } catch (err) {
          // Ignore scroll errors in jsdom or non-window environments.
        }
      }
    }
    setSelectedArticle(article);
    loadArticleAnalysis(article);
  }

  const resetSelectedArticleState = useCallback(() => {
    if (analysisAbortRef.current) {
      analysisAbortRef.current.abort();
    }
    if (comparisonAbortRef.current) {
      comparisonAbortRef.current.abort();
    }
    if (factCheckAbortRef.current) {
      factCheckAbortRef.current.abort();
    }
    activeAnalysisKeyRef.current = null;
    activeComparisonKeyRef.current = null;
    activeFactCheckKeyRef.current = null;
    setSelectedArticle(null);
    setAnalysisLoading(false);
    setAnalysisStatusText(null);
    setAnalysisError(null);
    setComparisonLoading(false);
    setComparisonStatusText(null);
    setComparisonError(null);
    setFactCheckLoading(false);
    setFactCheckStatusText(null);
    setFactCheckError(null);
  }, []);

  const handleClosePanel = useCallback(
    ({ fromPopstate = false } = {}) => {
      if (isMobileViewRef.current) {
        restoreMobileScrollRef.current = true;
      }
      resetSelectedArticleState();
      if (!fromPopstate && pushedMobileHistoryRef.current) {
        pushedMobileHistoryRef.current = false;
        if (
          typeof window !== 'undefined' &&
          window.history &&
          typeof window.history.back === 'function'
        ) {
          try {
            window.history.back();
          } catch (err) {
            // Ignore history errors.
          }
        }
      }
    },
    [resetSelectedArticleState]
  );

  useEffect(() => {
    if (typeof window === 'undefined') {
      return undefined;
    }
    function handlePopState() {
      if (pushedMobileHistoryRef.current && selectedArticleRef.current) {
        pushedMobileHistoryRef.current = false;
        handleClosePanel({ fromPopstate: true });
      }
    }
    window.addEventListener('popstate', handlePopState);
    return () => window.removeEventListener('popstate', handlePopState);
  }, [handleClosePanel]);

  function handleToggleTheme() {
    setTheme((prev) => (prev === 'light' ? 'dark' : 'light'));
  }

  function handleAuthSuccess(authData) {
    const token = authData && authData.access_token ? authData.access_token : '';
    const user = authData && authData.user ? authData.user : null;
    skipNextAuthFetchRef.current = Boolean(token && user);
    setAuthToken(token);
    setCurrentUser(user);
    setAnalysisByKey({});
    setComparisonByKey({});
    setFactCheckByKey({});
    setBriefingByDuration({});
    setBriefingError(null);
    try {
      window.localStorage.setItem(TOKEN_STORAGE_KEY, token);
    } catch (err) {
      // Ignore storage errors.
    }
    setAuthModalMode(null);

    if (pendingApiKeyAfterAuth) {
      setPendingApiKeyAfterAuth(false);
      if (user && user.has_google_api_key && selectedArticle) {
        loadArticleAnalysis(selectedArticle, {
          userOverride: user,
          tokenOverride: token,
        });
      } else {
        setUserMenuOpen(true);
        setShowApiKeyForm(true);
        setApiKeyError(null);
        setApiKeyStatus(null);
      }
    } else if (selectedArticle) {
      loadArticleAnalysis(selectedArticle, {
        userOverride: user,
        tokenOverride: token,
      });
    }
  }

  function handleLogout() {
    if (analysisAbortRef.current) {
      analysisAbortRef.current.abort();
    }
    if (comparisonAbortRef.current) {
      comparisonAbortRef.current.abort();
    }
    if (factCheckAbortRef.current) {
      factCheckAbortRef.current.abort();
    }
    if (briefingAbortRef.current) {
      briefingAbortRef.current.abort();
    }
    if (ttsPlayerRef.current) {
      ttsPlayerRef.current.stop();
    }
    activeAnalysisKeyRef.current = null;
    activeComparisonKeyRef.current = null;
    activeFactCheckKeyRef.current = null;
    activeBriefingDurationRef.current = null;
    setAuthToken('');
    setCurrentUser(null);
    setSelectedArticle(null);
    setAnalysisByKey({});
    setAnalysisLoading(false);
    setAnalysisStatusText(null);
    setAnalysisError(null);
    setComparisonByKey({});
    setComparisonLoading(false);
    setComparisonStatusText(null);
    setComparisonError(null);
    setFactCheckByKey({});
    setFactCheckLoading(false);
    setFactCheckStatusText(null);
    setFactCheckError(null);
    setBriefingByDuration({});
    setBriefingLoading(false);
    setBriefingStatusText(null);
    setBriefingError(null);
    setBriefingOpen(false);
    setShowApiKeyForm(false);
    setApiKeyInput('');
    setApiKeyStatus(null);
    setApiKeyError(null);
    setPendingApiKeyAfterAuth(false);
    setUserMenuOpen(false);
    try {
      window.localStorage.removeItem(TOKEN_STORAGE_KEY);
    } catch (err) {
      // Ignore storage errors.
    }
  }

  async function handleGoogleLogin({ onError } = {}) {
    if (googleAuthBusy) {
      return;
    }
    if (typeof onError === 'function') {
      onError(null);
    } else {
      setApiKeyError(null);
    }

    setGoogleAuthBusy(true);
    try {
      const accessToken = await requestGoogleAccessToken(googleClientId);
      const authData = await authenticateWithGoogle({ accessToken });
      setUserMenuOpen(false);
      handleAuthSuccess(authData);
    } catch (err) {
      const msg =
        err && err.message ? err.message : 'Unable to complete Google sign-in.';
      if (typeof onError === 'function') {
        onError(msg);
      } else {
        setApiKeyError(msg);
      }
    } finally {
      setGoogleAuthBusy(false);
    }
  }

  function handleOpenApiKeyFlow() {
    setApiKeyError(null);
    setApiKeyStatus(null);
    if (!currentUser) {
      setUserMenuOpen(false);
      setPendingApiKeyAfterAuth(true);
      setAuthModalMode('login');
      return;
    }
    setUserMenuOpen(true);
    setShowApiKeyForm(true);
  }

  async function handleSaveApiKey(event) {
    event.preventDefault();
    const cleaned = apiKeyInput.trim();
    if (cleaned.length < 10) {
      setApiKeyError('Please enter a valid Google API key.');
      return;
    }
    setApiKeySaving(true);
    setApiKeyError(null);
    setApiKeyStatus(null);
    try {
      const updatedUser = await saveGoogleApiKey({
        token: authToken,
        googleApiKey: cleaned,
      });
      setCurrentUser(updatedUser);
      setApiKeyInput('');
      setShowApiKeyForm(false);
      setApiKeyStatus('Google API key saved.');
      if (selectedArticle && updatedUser && updatedUser.has_google_api_key) {
        loadArticleAnalysis(selectedArticle, {
          userOverride: updatedUser,
          tokenOverride: authToken,
        });
      }
    } catch (err) {
      if (err && err.status === 401) {
        handleLogout();
        return;
      }
      setApiKeyError(err && err.message ? err.message : 'Failed to save API key.');
    } finally {
      setApiKeySaving(false);
    }
  }

  async function handleRemoveApiKey() {
    setApiKeySaving(true);
    setApiKeyError(null);
    setApiKeyStatus(null);
    try {
      const updatedUser = await deleteGoogleApiKey({ token: authToken });
      if (analysisAbortRef.current) {
        analysisAbortRef.current.abort();
      }
      activeAnalysisKeyRef.current = null;
      setCurrentUser(updatedUser);
      setAnalysisLoading(false);
      setAnalysisStatusText(null);
      setShowApiKeyForm(false);
      setApiKeyStatus('Google API key removed.');
    } catch (err) {
      if (err && err.status === 401) {
        handleLogout();
        return;
      }
      setApiKeyError(err && err.message ? err.message : 'Failed to remove API key.');
    } finally {
      setApiKeySaving(false);
    }
  }

  function handleSubmit(event) {
    event.preventDefault();
    const cleaned = queryInput.trim();
    if (!cleaned) {
      setError('Please enter a search query.');
      return;
    }
    runSearch(cleaned, 0);
  }

  function handleCategoryClick(categoryId) {
    if (!categoryId) {
      return;
    }
    if (
      (categoryId === DEFAULT_CATEGORY_ID &&
        feedMode === 'homepage' &&
        skip === 0 &&
        !loading) ||
      (feedMode === 'category' &&
        activeCategory === categoryId &&
        skip === 0 &&
        !loading)
    ) {
      return;
    }
    setQueryInput('');
    runCategoryFeed(categoryId, 0);
  }

  function handlePreviousPage() {
    if (loading || skip <= 0) {
      return;
    }
    const nextSkip = Math.max(0, skip - PAGE_SIZE);
    if (feedMode === 'homepage') {
      runHomepageFeed(nextSkip);
    } else if (feedMode === 'category' && activeCategory) {
      runCategoryFeed(activeCategory, nextSkip);
    } else if (activeQuery) {
      runSearch(activeQuery, nextSkip);
    }
  }

  function handleNextPage() {
    if (loading || skip + PAGE_SIZE >= totalArticles) {
      return;
    }
    const nextSkip = skip + PAGE_SIZE;
    if (feedMode === 'homepage') {
      runHomepageFeed(nextSkip);
    } else if (feedMode === 'category' && activeCategory) {
      runCategoryFeed(activeCategory, nextSkip);
    } else if (activeQuery) {
      runSearch(activeQuery, nextSkip);
    }
  }

  function handleRetry() {
    if (loading) {
      return;
    }
    if (feedMode === 'homepage') {
      runHomepageFeed(skip);
    } else if (feedMode === 'category' && activeCategory) {
      runCategoryFeed(activeCategory, skip, { force: true });
    } else if (activeQuery) {
      runSearch(activeQuery, skip);
    }
  }

  const currentPage = Math.floor(skip / PAGE_SIZE) + 1;
  const totalPages = Math.max(1, Math.ceil(totalArticles / PAGE_SIZE));
  const startItem = articles.length > 0 ? skip + 1 : 0;
  const endItem = skip + articles.length;
  const isMobileArticlePage = Boolean(isMobileView && selectedArticle);
  const isSplitOpen = Boolean(!isMobileView && selectedArticle && articles.length > 0);
  const userInitial =
    currentUser && (currentUser.name || currentUser.email)
      ? (currentUser.name || currentUser.email).trim().charAt(0).toUpperCase()
      : '';

  useEffect(() => {
    if (!isMobileArticlePage && restoreMobileScrollRef.current) {
      restoreMobileScrollRef.current = false;
      if (typeof window !== 'undefined' && typeof window.scrollTo === 'function') {
        try {
          window.scrollTo(0, mobileFeedScrollYRef.current || 0);
        } catch (err) {
          // Ignore scroll errors in jsdom or constrained environments.
        }
      }
    }
  }, [isMobileArticlePage]);

  function handleSelectBriefingFromMenu() {
    setUserMenuOpen(false);
    if (isMobileArticlePage) {
      resetSelectedArticleState();
      if (pushedMobileHistoryRef.current) {
        pushedMobileHistoryRef.current = false;
        if (
          typeof window !== 'undefined' &&
          window.history &&
          typeof window.history.back === 'function'
        ) {
          try {
            window.history.back();
          } catch (err) {
            // Ignore history errors.
          }
        }
      }
      if (!briefingOpen) {
        handleToggleBriefing();
      }
      return;
    }
    handleToggleBriefing();
  }

  function renderHeaderUtilities({ showBriefingOption = true } = {}) {
    return (
      <div className="topbar-actions">
        <div className="user-menu-wrap" ref={userMenuRef}>
          <button
            type="button"
            className={`user-icon-button ${currentUser ? 'is-signed-in' : ''}`}
            aria-label="Account menu"
            aria-expanded={userMenuOpen}
            aria-haspopup="true"
            onClick={() => {
              setUserMenuOpen((prev) => !prev);
              setApiKeyError(null);
              setApiKeyStatus(null);
            }}
          >
            {currentUser ? (
              <span className="user-avatar-initial">{userInitial}</span>
            ) : (
              <svg
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.9"
                className="user-icon-svg"
                aria-hidden="true"
              >
                <circle cx="12" cy="8" r="4" />
                <path d="M4 20c0-4 3.6-6.5 8-6.5s8 2.5 8 6.5" />
              </svg>
            )}
            {currentUser && currentUser.has_google_api_key && (
              <span className="user-key-dot" title="Google API key configured" />
            )}
          </button>

          {userMenuOpen && (
            <div className="user-dropdown" role="menu" aria-label="User account">
              {!currentUser ? (
                <>
                  <div className="user-dropdown-header">
                    <strong>Your Account</strong>
                    <span>Sign in with Google or your News Unbiased account.</span>
                  </div>
                  {apiKeyError && (
                    <div className="menu-feedback is-error" role="alert">
                      {apiKeyError}
                    </div>
                  )}
                  <div className="user-dropdown-actions">
                    <button
                      type="button"
                      className="google-auth-button"
                      disabled={googleAuthBusy}
                      onClick={() => handleGoogleLogin({ onError: setApiKeyError })}
                    >
                      <GoogleLogoIcon />
                      <span>
                        {googleAuthBusy ? 'Connecting...' : 'Continue with Google'}
                      </span>
                    </button>
                    <button
                      type="button"
                      className="menu-action-button is-primary"
                      onClick={() => {
                        setUserMenuOpen(false);
                        setPendingApiKeyAfterAuth(false);
                        setAuthModalMode('login');
                      }}
                    >
                      Log in
                    </button>
                    <button
                      type="button"
                      className="menu-action-button"
                      onClick={() => {
                        setUserMenuOpen(false);
                        setPendingApiKeyAfterAuth(false);
                        setAuthModalMode('signup');
                      }}
                    >
                      Create account
                    </button>
                    <button
                      type="button"
                      className="menu-action-link"
                      onClick={handleOpenApiKeyFlow}
                    >
                      Add Google API Key
                    </button>
                  </div>
                </>
              ) : (
                <>
                  <div className="user-dropdown-header">
                    <strong>{currentUser.name}</strong>
                    <span>{currentUser.email}</span>
                    <div className="api-key-badge-row">
                      <span
                        className={`api-key-badge ${
                          currentUser.has_google_api_key ? 'is-set' : ''
                        }`}
                      >
                        {currentUser.has_google_api_key
                          ? `Google API Key (${currentUser.google_api_key_hint})`
                          : 'No Google API key added'}
                      </span>
                    </div>
                  </div>

                  {apiKeyStatus && (
                    <div className="menu-feedback is-success">{apiKeyStatus}</div>
                  )}
                  {apiKeyError && (
                    <div className="menu-feedback is-error" role="alert">
                      {apiKeyError}
                    </div>
                  )}

                  {showApiKeyForm ? (
                    <form className="api-key-form" onSubmit={handleSaveApiKey}>
                      <label htmlFor="google-api-key-input">
                        Google API Key
                      </label>
                      <input
                        id="google-api-key-input"
                        type="password"
                        autoComplete="off"
                        spellCheck={false}
                        placeholder="AIza..."
                        value={apiKeyInput}
                        onChange={(event) => setApiKeyInput(event.target.value)}
                      />
                      <div className="api-key-guide" aria-label="How to get a Gemini API key">
                        <p className="api-key-guide-title">
                          Where to find or create your Gemini API key:
                        </p>
                        <ol className="api-key-guide-steps">
                          <li>
                            Visit{' '}
                            <a
                              href="https://aistudio.google.com/apikey"
                              target="_blank"
                              rel="noopener noreferrer"
                            >
                              Google AI Studio
                            </a>{' '}
                            and sign in with your Google account.
                          </li>
                          <li>
                            Click <strong>Create API key</strong> (or copy an existing{' '}
                            <code>AIza...</code> key).
                          </li>
                          <li>Paste the key above and click Save key.</li>
                        </ol>
                      </div>
                      <div className="api-key-form-buttons">
                        <button
                          type="submit"
                          className="menu-action-button is-primary"
                          disabled={apiKeySaving}
                        >
                          {apiKeySaving ? 'Saving...' : 'Save key'}
                        </button>
                        <button
                          type="button"
                          className="menu-action-button"
                          onClick={() => {
                            setShowApiKeyForm(false);
                            setApiKeyError(null);
                          }}
                          disabled={apiKeySaving}
                        >
                          Cancel
                        </button>
                      </div>
                    </form>
                  ) : (
                    <div className="user-dropdown-actions">
                      <button
                        type="button"
                        className="menu-action-button is-primary"
                        onClick={() => {
                          setShowApiKeyForm(true);
                          setApiKeyError(null);
                          setApiKeyStatus(null);
                        }}
                      >
                        {currentUser.has_google_api_key
                          ? 'Update Google API Key'
                          : 'Add Google API Key'}
                      </button>

                      {!currentUser.has_google_api_key && (
                        <details className="api-key-help-details">
                          <summary>How to get a Gemini API key</summary>
                          <ol className="api-key-guide-steps">
                            <li>
                              Open{' '}
                              <a
                                href="https://aistudio.google.com/apikey"
                                target="_blank"
                                rel="noopener noreferrer"
                              >
                                Google AI Studio
                              </a>{' '}
                              and sign in.
                            </li>
                            <li>
                              Click <strong>Create API key</strong> or copy your existing{' '}
                              <code>AIza...</code> key.
                            </li>
                            <li>Return here, click Add Google API Key, and save it.</li>
                          </ol>
                        </details>
                      )}

                      {currentUser.has_google_api_key && (
                        <button
                          type="button"
                          className="menu-action-button"
                          onClick={handleRemoveApiKey}
                          disabled={apiKeySaving}
                        >
                          Remove Google API Key
                        </button>
                      )}
                    </div>
                  )}
                </>
              )}

              <div className="user-dropdown-options" aria-label="App options">
                {showBriefingOption && (
                  <button
                    type="button"
                    className={`menu-option-button ${briefingOpen ? 'is-active' : ''}`}
                    onClick={handleSelectBriefingFromMenu}
                    aria-pressed={briefingOpen}
                  >
                    <span className="menu-option-label">
                      <span aria-hidden="true">🎧</span>
                      <span>Daily Briefing</span>
                    </span>
                    <span className="menu-option-state">
                      {briefingOpen ? 'Open' : 'Audio'}
                    </span>
                  </button>
                )}

                <button
                  type="button"
                  className="menu-option-button"
                  onClick={handleToggleTheme}
                  aria-label={
                    theme === 'light' ? 'Switch to dark mode' : 'Switch to light mode'
                  }
                  aria-pressed={theme === 'dark'}
                >
                  <span className="menu-option-label">
                    <span className="theme-toggle-icon" aria-hidden="true">
                      {theme === 'light' ? '🌙' : '☀️'}
                    </span>
                    <span>{theme === 'light' ? 'Dark mode' : 'Light mode'}</span>
                  </span>
                  <span className="menu-option-state">
                    {theme === 'light' ? 'Off' : 'On'}
                  </span>
                </button>
              </div>

              {currentUser && (
                <div className="user-dropdown-footer">
                  <button
                    type="button"
                    className="menu-action-button is-logout"
                    onClick={handleLogout}
                  >
                    Log out
                  </button>
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    );
  }

  return (
    <div className="App" data-theme={theme}>
      {isMobileArticlePage ? (
        <>
          <header className="topbar mobile-article-header">
            <div className="topbar-inner mobile-article-topbar-inner">
              <button
                type="button"
                className="mobile-back-button"
                onClick={() => handleClosePanel()}
                aria-label="Back to home"
              >
                <span aria-hidden="true">&larr;</span>
                <span>Back to Home</span>
              </button>

              {renderHeaderUtilities()}
            </div>
          </header>

          <main className="main-content is-mobile-article-page">
            <ArticleAnalysisPanel
              article={selectedArticle}
              analysis={analysisByKey[getArticleKey(selectedArticle)] || null}
              loading={analysisLoading}
              loadingMessage={analysisStatusText}
              error={analysisError}
              comparison={comparisonByKey[getArticleKey(selectedArticle)] || null}
              comparisonLoading={comparisonLoading}
              comparisonStatusText={comparisonStatusText}
              comparisonError={comparisonError}
              factCheck={factCheckByKey[getArticleKey(selectedArticle)] || null}
              factCheckLoading={factCheckLoading}
              factCheckStatusText={factCheckStatusText}
              factCheckError={factCheckError}
              isSignedIn={Boolean(currentUser)}
              authToken={authToken}
              isMobilePage
              onClose={() => handleClosePanel()}
              onRetry={() => loadArticleAnalysis(selectedArticle, { force: true })}
              onReanalyze={() => loadArticleAnalysis(selectedArticle, { force: true })}
              onCompare={() => loadArticleComparison(selectedArticle, { force: false })}
              onRetryComparison={() => loadArticleComparison(selectedArticle, { force: true })}
              onRecompare={() => loadArticleComparison(selectedArticle, { force: true })}
              onFactCheck={() => loadArticleFactCheck(selectedArticle, { force: false })}
              onRetryFactCheck={() => loadArticleFactCheck(selectedArticle, { force: true })}
              onRecheckFactCheck={() => loadArticleFactCheck(selectedArticle, { force: true })}
              onOpenApiKeySetup={handleOpenApiKeyFlow}
            />
          </main>
        </>
      ) : (
        <>
          <header className="topbar">
            <div className="topbar-inner">
              <button
                type="button"
                className="brand-lockup brand-button"
                onClick={() => {
                  setQueryInput('');
                  runHomepageFeed(0);
                }}
                aria-label="News Unbiased homepage"
              >
                <img src={logo} alt="News Unbiased logo" className="brand-logo" />
                <div className="brand-text">
                  <span className="brand-name">News Unbiased</span>
                  <span className="brand-tag">Independent News Lens</span>
                </div>
              </button>

              <form className="search-form" onSubmit={handleSubmit} role="search">
                <label htmlFor="search-query" className="sr-only">
                  Search news topics
                </label>
                <input
                  id="search-query"
                  type="search"
                  className="search-input"
                  placeholder="Search topics, events, or regions..."
                  value={queryInput}
                  onChange={(event) => setQueryInput(event.target.value)}
                />
                <button
                  type="submit"
                  className="search-button"
                  disabled={loading && feedMode === 'search'}
                >
                  {loading && feedMode === 'search' ? 'Searching...' : 'Search'}
                </button>
              </form>

              {renderHeaderUtilities()}
            </div>

            <nav className="topic-ribbon" aria-label="News categories">
              <div className="topic-ribbon-inner">
                {categories.map((cat) => {
                  const isActive =
                    (cat.id === DEFAULT_CATEGORY_ID &&
                      feedMode === 'homepage' &&
                      activeCategory === DEFAULT_CATEGORY_ID) ||
                    (feedMode === 'category' && activeCategory === cat.id);
                  return (
                    <button
                      key={cat.id}
                      type="button"
                      className={`topic-pill ${isActive ? 'is-active' : ''}`}
                      aria-pressed={isActive}
                      onClick={() => handleCategoryClick(cat.id)}
                    >
                      {cat.name}
                    </button>
                  );
                })}
              </div>
            </nav>
          </header>

          <main className={`main-content ${isSplitOpen ? 'is-split-view' : ''}`}>
        {briefingOpen && (
          <DailyBriefingSection
            briefing={briefingByDuration[briefingDuration] || null}
            durationType={briefingDuration}
            loading={briefingLoading}
            statusText={briefingStatusText}
            error={briefingError}
            ttsState={ttsState}
            isSignedIn={Boolean(currentUser)}
            selectedArticle={selectedArticle}
            onSelectDuration={handleSelectBriefingDuration}
            onGenerate={() => loadDailyBriefing(briefingDuration, { force: false })}
            onRegenerate={() => loadDailyBriefing(briefingDuration, { force: true })}
            onPlayPause={handlePlayPauseBriefing}
            onRestart={handleRestartBriefing}
            onChangeRate={handleChangeBriefingRate}
            onChangeVoice={handleChangeBriefingVoice}
            onSeek={handleSeekBriefing}
            onJumpToStory={handleJumpToBriefingStory}
            onNavigateToArticle={handleNavigateToBriefingStory}
            onClose={handleCloseBriefing}
            onOpenApiKeySetup={handleOpenApiKeyFlow}
          />
        )}

        {error && (
          <div className="status-banner status-error" role="alert">
            <span>{error}</span>
            {activeQuery && (
              <button
                type="button"
                className="retry-button"
                onClick={handleRetry}
                disabled={loading}
              >
                Retry
              </button>
            )}
          </div>
        )}

        {loading && (
          <div className="status-banner status-loading" role="status">
            Fetching articles for &ldquo;{activeQuery}&rdquo;...
          </div>
        )}

        {!loading && !error && !hasSearched && (
          <section className="hero-card">
            <div className="hero-logo-wrap">
              <img src={logo} alt="" className="hero-logo" aria-hidden="true" />
            </div>
            <h1 className="hero-heading">Read every headline with context.</h1>
            <p className="hero-copy">
              Enter a topic above to search live news coverage, then click any story to
              view its neutral AI summary and political bias breakdown side-by-side.
            </p>
          </section>
        )}

        {!loading && !error && hasSearched && articles.length === 0 && (
          <>
            <FilterSortBar
              filters={filters}
              onChangeFilters={handleFiltersChange}
              onResetFilters={handleResetFilters}
              availablePublishers={availablePublishers}
              availableCountries={availableCountries}
              allowRelevance={feedMode === 'category' || feedMode === 'search'}
            />
            <div className="empty-state">
              {feedMode === 'category'
                ? filters.publishers.length > 0 ||
                  filters.country ||
                  filters.dateRange ||
                  filters.hasImage ||
                  filters.hasAnalysis
                  ? `No articles match your current filters in "${activeQuery}". Try clearing filters or checking another category.`
                  : `No articles are currently available in "${activeQuery}". Try another category or check back soon.`
                : `No articles found for "${activeQuery}". Try clearing filters or using a different search term.`}
            </div>
          </>
        )}

        {articles.length > 0 && (
          <div className={`workspace-layout ${isSplitOpen ? 'has-analysis-pane' : ''}`}>
            <section className="results-pane">
              <div className="results-bar">
                <div className="results-heading-group">
                  <h1 className="results-heading">{activeQuery}</h1>
                  {feedMode === 'search' && correctedQuery && (
                    <span className="results-count">
                      Showing results for &ldquo;{correctedQuery}&rdquo; (instead of &ldquo;{activeQuery}&rdquo;)
                    </span>
                  )}
                  <span className="results-count">
                    Showing {startItem}&ndash;{endItem} of {totalArticles} stories
                  </span>
                </div>
              </div>

              <FilterSortBar
                filters={filters}
                onChangeFilters={handleFiltersChange}
                onResetFilters={handleResetFilters}
                availablePublishers={availablePublishers}
                availableCountries={availableCountries}
                viewModeToggle={
                  <ViewModeToggle viewMode={viewMode} onChange={handleViewModeChange} />
                }
              />

              <ul className={`article-grid is-view-${viewMode}`}>
                {articles.map((article, index) => {
                  const key = getArticleKey(article);
                  return (
                    <ArticleCard
                      key={key}
                      article={article}
                      isSelected={Boolean(
                        selectedArticle && getArticleKey(selectedArticle) === key
                      )}
                      searchRevision={searchRevision}
                      eagerLoad={index < 6}
                      viewMode={viewMode}
                      onSelect={handleSelectArticle}
                    />
                  );
                })}
              </ul>

              <nav className="pagination" aria-label="Search results pagination">
                <button
                  type="button"
                  className="page-button"
                  onClick={handlePreviousPage}
                  disabled={loading || skip <= 0}
                >
                  Previous
                </button>

                <span className="page-info">
                  Page {currentPage} of {totalPages}
                </span>

                <button
                  type="button"
                  className="page-button"
                  onClick={handleNextPage}
                  disabled={loading || skip + PAGE_SIZE >= totalArticles}
                >
                  Next
                </button>
              </nav>
            </section>

            {isSplitOpen && (
              <ArticleAnalysisPanel
                article={selectedArticle}
                analysis={analysisByKey[getArticleKey(selectedArticle)] || null}
                loading={analysisLoading}
                loadingMessage={analysisStatusText}
                error={analysisError}
                comparison={comparisonByKey[getArticleKey(selectedArticle)] || null}
                comparisonLoading={comparisonLoading}
                comparisonStatusText={comparisonStatusText}
                comparisonError={comparisonError}
                factCheck={factCheckByKey[getArticleKey(selectedArticle)] || null}
                factCheckLoading={factCheckLoading}
                factCheckStatusText={factCheckStatusText}
                factCheckError={factCheckError}
                isSignedIn={Boolean(currentUser)}
                authToken={authToken}
                onClose={handleClosePanel}
                onRetry={() => loadArticleAnalysis(selectedArticle, { force: true })}
                onReanalyze={() => loadArticleAnalysis(selectedArticle, { force: true })}
                onCompare={() => loadArticleComparison(selectedArticle, { force: false })}
                onRetryComparison={() => loadArticleComparison(selectedArticle, { force: true })}
                onRecompare={() => loadArticleComparison(selectedArticle, { force: true })}
                onFactCheck={() => loadArticleFactCheck(selectedArticle, { force: false })}
                onRetryFactCheck={() => loadArticleFactCheck(selectedArticle, { force: true })}
                onRecheckFactCheck={() => loadArticleFactCheck(selectedArticle, { force: true })}
                onOpenApiKeySetup={handleOpenApiKeyFlow}
              />
            )}
          </div>
        )}
      </main>
        </>
      )}

      {authModalMode && (
        <AuthModal
          initialMode={authModalMode}
          pendingApiKeyAfterAuth={pendingApiKeyAfterAuth}
          googleAuthBusy={googleAuthBusy}
          onGoogleLogin={handleGoogleLogin}
          onClose={() => {
            setAuthModalMode(null);
            setPendingApiKeyAfterAuth(false);
          }}
          onSuccess={handleAuthSuccess}
        />
      )}
      <Analytics />
    </div>
  );
}

export default App;
