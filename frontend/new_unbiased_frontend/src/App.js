import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import {
  analyzeArticle,
  compareArticle,
  deleteGoogleApiKey,
  factCheckArticle,
  fetchArticleAnalysis,
  fetchArticleComparison,
  fetchArticleFactCheck,
  fetchArticleImages,
  fetchCurrentUser,
  fetchHomepageFeed,
  loginUser,
  saveGoogleApiKey,
  searchArticles,
  signupUser,
} from './api/newsApi';
import logo from './assets/logo.jpg';
import './App.css';

const PAGE_SIZE = 15;
const THEME_STORAGE_KEY = 'news_unbiased_theme';
const TOKEN_STORAGE_KEY = 'news_unbiased_token';
const SUGGESTED_TOPICS = [
  'India',
  'Technology',
  'Global Economy',
  'Climate',
  'World Politics',
  'Artificial Intelligence',
];
const IMAGE_POLL_DELAYS_MS = [2000, 4500, 7500, 11500, 16000];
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

function AuthModal({
  initialMode,
  pendingApiKeyAfterAuth,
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

function ArticleCard({ article, isSelected, searchRevision, eagerLoad = true, onSelect }) {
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

  return (
    <li className="article-grid-item">
      <button
        type="button"
        className={`article-card article-card-button ${isSelected ? 'is-selected' : ''}`}
        aria-pressed={isSelected}
        onClick={() => onSelect(article)}
      >
        <div className="article-media">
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

          <div className="article-card-footer">
            <span className="card-cta">
              {isSelected ? 'Viewing AI analysis' : 'AI summary & bias check'}
            </span>
          </div>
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

  return (
    <aside
      className="analysis-pane"
      aria-label="Article AI analysis"
      aria-labelledby="analysis-article-title"
    >
      <div className="analysis-pane-topbar">
        <span className="analysis-pane-eyebrow">AI Article Analysis</span>
        <button
          type="button"
          className="pane-close-button"
          onClick={onClose}
          aria-label="Close analysis panel"
        >
          &times;
        </button>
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

        <div className="pane-footer">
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
    </aside>
  );
}

function App() {
  const [theme, setTheme] = useState(getInitialTheme);
  const [queryInput, setQueryInput] = useState('');
  const [activeQuery, setActiveQuery] = useState('Top Stories');
  const [feedMode, setFeedMode] = useState('homepage');
  const [skip, setSkip] = useState(0);
  const [articles, setArticles] = useState([]);
  const [totalArticles, setTotalArticles] = useState(0);
  const [feedStale, setFeedStale] = useState(false);
  const [feedCached, setFeedCached] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [hasSearched, setHasSearched] = useState(false);
  const [searchRevision, setSearchRevision] = useState(0);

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

  const [authToken, setAuthToken] = useState(getInitialToken);
  const [currentUser, setCurrentUser] = useState(null);
  const [userMenuOpen, setUserMenuOpen] = useState(false);
  const [authModalMode, setAuthModalMode] = useState(null);
  const [pendingApiKeyAfterAuth, setPendingApiKeyAfterAuth] = useState(false);
  const [showApiKeyForm, setShowApiKeyForm] = useState(false);
  const [apiKeyInput, setApiKeyInput] = useState('');
  const [apiKeySaving, setApiKeySaving] = useState(false);
  const [apiKeyStatus, setApiKeyStatus] = useState(null);
  const [apiKeyError, setApiKeyError] = useState(null);

  const abortControllerRef = useRef(null);
  const analysisAbortRef = useRef(null);
  const activeAnalysisKeyRef = useRef(null);
  const comparisonAbortRef = useRef(null);
  const activeComparisonKeyRef = useRef(null);
  const factCheckAbortRef = useRef(null);
  const activeFactCheckKeyRef = useRef(null);
  const userMenuRef = useRef(null);
  const skipNextAuthFetchRef = useRef(false);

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

  const runHomepageFeed = useCallback(async (nextSkip = 0) => {
    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
    }
    const controller = new AbortController();
    abortControllerRef.current = controller;

    setLoading(true);
    setError(null);
    setFeedMode('homepage');
    setActiveQuery('Top Stories');
    setSkip(nextSkip);
    setSelectedArticle(null);
    setAnalysisLoading(false);
    setAnalysisStatusText(null);
    setAnalysisError(null);
    activeAnalysisKeyRef.current = null;

    try {
      const data = await fetchHomepageFeed({
        skip: nextSkip,
        limit: PAGE_SIZE,
        signal: controller.signal,
      });

      if (controller.signal.aborted) {
        return;
      }

      setArticles(Array.isArray(data.articles) ? data.articles : []);
      setTotalArticles(typeof data.total_articles === 'number' ? data.total_articles : 0);
      setFeedStale(Boolean(data.stale));
      setFeedCached(Boolean(data.cached));
      setSkip(typeof data.skip === 'number' ? data.skip : nextSkip);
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
    runHomepageFeed(0);
  }, [runHomepageFeed]);

  async function runSearch(searchQuery, nextSkip) {
    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
    }
    const controller = new AbortController();
    abortControllerRef.current = controller;

    setLoading(true);
    setError(null);
    setFeedMode('search');
    setActiveQuery(searchQuery);
    setSkip(nextSkip);
    setSelectedArticle(null);
    setAnalysisLoading(false);
    setAnalysisStatusText(null);
    setAnalysisError(null);
    activeAnalysisKeyRef.current = null;

    try {
      const data = await searchArticles({
        query: searchQuery,
        skip: nextSkip,
        limit: PAGE_SIZE,
        signal: controller.signal,
      });

      if (controller.signal.aborted) {
        return;
      }

      setArticles(Array.isArray(data.articles) ? data.articles : []);
      setTotalArticles(typeof data.total_articles === 'number' ? data.total_articles : 0);
      setFeedStale(Boolean(data.stale));
      setFeedCached(Boolean(data.cached));
      setSkip(typeof data.skip === 'number' ? data.skip : nextSkip);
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
    setSelectedArticle(article);
    loadArticleAnalysis(article);
  }

  function handleClosePanel() {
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
  }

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
    activeAnalysisKeyRef.current = null;
    activeComparisonKeyRef.current = null;
    activeFactCheckKeyRef.current = null;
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

  function handleTopicClick(topic) {
    setQueryInput(topic);
    runSearch(topic, 0);
  }

  function handlePreviousPage() {
    if (loading || skip <= 0) {
      return;
    }
    const nextSkip = Math.max(0, skip - PAGE_SIZE);
    if (feedMode === 'homepage') {
      runHomepageFeed(nextSkip);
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
    } else if (activeQuery) {
      runSearch(activeQuery, skip);
    }
  }

  const currentPage = Math.floor(skip / PAGE_SIZE) + 1;
  const totalPages = Math.max(1, Math.ceil(totalArticles / PAGE_SIZE));
  const startItem = articles.length > 0 ? skip + 1 : 0;
  const endItem = skip + articles.length;
  const isSplitOpen = Boolean(selectedArticle && articles.length > 0);
  const userInitial =
    currentUser && (currentUser.name || currentUser.email)
      ? (currentUser.name || currentUser.email).trim().charAt(0).toUpperCase()
      : '';

  return (
    <div className="App" data-theme={theme}>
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

          <div className="topbar-actions">
            <button
              type="button"
              className="theme-toggle"
              onClick={handleToggleTheme}
              aria-label={
                theme === 'light' ? 'Switch to dark mode' : 'Switch to light mode'
              }
              aria-pressed={theme === 'dark'}
            >
              <span className="theme-toggle-icon" aria-hidden="true">
                {theme === 'light' ? '🌙' : '☀️'}
              </span>
              <span>{theme === 'light' ? 'Dark' : 'Light'}</span>
            </button>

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
                        <span>Sign in to save and use your Google API key.</span>
                      </div>
                      <div className="user-dropdown-actions">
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

                      <div className="user-dropdown-footer">
                        <button
                          type="button"
                          className="menu-action-button is-logout"
                          onClick={handleLogout}
                        >
                          Log out
                        </button>
                      </div>
                    </>
                  )}
                </div>
              )}
            </div>
          </div>
        </div>

        <nav className="topic-ribbon" aria-label="Trending topics">
          <div className="topic-ribbon-inner">
            {SUGGESTED_TOPICS.map((topic) => {
              const isActive =
                feedMode === 'search' &&
                activeQuery &&
                activeQuery.toLowerCase() === topic.toLowerCase();
              return (
                <button
                  key={topic}
                  type="button"
                  className={`topic-pill ${isActive ? 'is-active' : ''}`}
                  onClick={() => handleTopicClick(topic)}
                >
                  {topic}
                </button>
              );
            })}
          </div>
        </nav>
      </header>

      <main className={`main-content ${isSplitOpen ? 'is-split-view' : ''}`}>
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
          <div className="empty-state">
            No articles found for &ldquo;{activeQuery}&rdquo;. Try a different search term.
          </div>
        )}

        {articles.length > 0 && (
          <div className={`workspace-layout ${isSplitOpen ? 'has-analysis-pane' : ''}`}>
            <section className="results-pane">
              <div className="results-bar">
                <div className="results-heading-group">
                  <h1 className="results-heading">{activeQuery}</h1>
                  <span className="results-count">
                    Showing {startItem}&ndash;{endItem} of {totalArticles} stories
                  </span>
                </div>
                <span className="saved-badge">
                  {feedStale
                    ? 'Cached fallback feed'
                    : feedCached
                      ? 'Cached RSS feed'
                      : 'Live RSS feed'}
                </span>
              </div>

              <ul className="article-grid">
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

      {authModalMode && (
        <AuthModal
          initialMode={authModalMode}
          pendingApiKeyAfterAuth={pendingApiKeyAfterAuth}
          onClose={() => {
            setAuthModalMode(null);
            setPendingApiKeyAfterAuth(false);
          }}
          onSuccess={handleAuthSuccess}
        />
      )}
    </div>
  );
}

export default App;
