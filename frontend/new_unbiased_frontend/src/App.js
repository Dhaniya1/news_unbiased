import { useEffect, useRef, useState } from 'react';
import { analyzeArticle, fetchArticleImages, searchArticles } from './api/newsApi';
import logo from './assets/logo.jpg';
import './App.css';

const PAGE_SIZE = 15;
const THEME_STORAGE_KEY = 'news_unbiased_theme';
const SUGGESTED_TOPICS = [
  'India',
  'Technology',
  'Global Economy',
  'Climate',
  'World Politics',
  'Artificial Intelligence',
];
const IMAGE_POLL_DELAYS_MS = [2200, 5000];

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

function extractArticleSource(title, link) {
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
    return parsed.protocol === 'http:' || parsed.protocol === 'https:';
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

function ArticleCard({ article, index, isSelected, onSelect }) {
  const [imgFailed, setImgFailed] = useState(false);
  const [imgLoaded, setImgLoaded] = useState(false);
  const source = extractArticleSource(article.title, article.link);
  const imageUrl = extractArticleImage(article);
  const showImage = Boolean(imageUrl && !imgFailed);

  useEffect(() => {
    setImgFailed(false);
    setImgLoaded(false);
  }, [imageUrl]);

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
                className={`article-image ${imgLoaded ? 'is-loaded' : 'is-loading'}`}
                src={imageUrl}
                alt={article.title || 'Article image'}
                loading={index < 6 ? 'eager' : 'lazy'}
                decoding="async"
                onLoad={() => setImgLoaded(true)}
                onError={() => setImgFailed(true)}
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

function ArticleAnalysisPanel({
  article,
  analysis,
  loading,
  error,
  onClose,
  onRetry,
  onReanalyze,
}) {
  const [imgFailed, setImgFailed] = useState(false);

  useEffect(() => {
    setImgFailed(false);
  }, [article]);

  useEffect(() => {
    function handleKeyDown(event) {
      if (event.key === 'Escape') {
        onClose();
      }
    }
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [onClose]);

  const source = extractArticleSource(article.title, article.link);
  const imageUrl = extractArticleImage(article);
  const showImage = Boolean(imageUrl && !imgFailed);
  const validLink = isSafeHttpUrl(article.link);

  const leaningScore =
    analysis && typeof analysis.bias_leaning_score === 'number'
      ? Math.max(-100, Math.min(100, analysis.bias_leaning_score))
      : 0;
  const leaningPercent = ((leaningScore + 100) / 2).toFixed(1);
  const biasScore =
    analysis && typeof analysis.bias_score === 'number'
      ? Math.max(0, Math.min(100, analysis.bias_score))
      : 0;
  const biasMeta = getBiasLevelLabel(biasScore);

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
            className="pane-image"
            src={imageUrl}
            alt={article.title || 'Article image'}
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
            Generating AI summary and bias analysis...
          </div>
        )}

        {error && (
          <div className="status-banner status-error" role="alert">
            <span>{error}</span>
            <button
              type="button"
              className="retry-button"
              onClick={onRetry}
              disabled={loading}
            >
              Retry
            </button>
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
              <p className="analysis-summary-text">{analysis.summary}</p>
            </section>

            <section className="analysis-section" aria-label="Bias meter">
              <h3 className="analysis-heading">Bias Meter</h3>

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
          </div>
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
  const [activeQuery, setActiveQuery] = useState('');
  const [skip, setSkip] = useState(0);
  const [articles, setArticles] = useState([]);
  const [totalArticles, setTotalArticles] = useState(0);
  const [newArticlesSaved, setNewArticlesSaved] = useState(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [hasSearched, setHasSearched] = useState(false);

  const [selectedArticle, setSelectedArticle] = useState(null);
  const [analysisById, setAnalysisById] = useState({});
  const [analysisLoading, setAnalysisLoading] = useState(false);
  const [analysisError, setAnalysisError] = useState(null);

  const abortControllerRef = useRef(null);
  const analysisAbortRef = useRef(null);

  useEffect(() => {
    document.documentElement.setAttribute('data-theme', theme);
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, theme);
    } catch (err) {
      // Ignore storage access errors.
    }
  }, [theme]);

  useEffect(() => {
    return () => {
      if (abortControllerRef.current) {
        abortControllerRef.current.abort();
      }
      if (analysisAbortRef.current) {
        analysisAbortRef.current.abort();
      }
    };
  }, []);

  const missingImageIdsKey = articles
    .filter((article) => article.id != null && !extractArticleImage(article))
    .map((article) => article.id)
    .join(',');

  useEffect(() => {
    if (!missingImageIdsKey) {
      return undefined;
    }

    const ids = missingImageIdsKey.split(',').map(Number);
    const controller = new AbortController();
    const timers = IMAGE_POLL_DELAYS_MS.map((delayMs) =>
      setTimeout(async () => {
        if (controller.signal.aborted) {
          return;
        }
        try {
          const data = await fetchArticleImages({ ids, signal: controller.signal });
          const imageMap = data && data.images ? data.images : {};
          if (Object.keys(imageMap).length === 0) {
            return;
          }
          setArticles((prev) =>
            prev.map((item) =>
              imageMap[item.id] && !item.img_url
                ? { ...item, img_url: imageMap[item.id] }
                : item
            )
          );
          setSelectedArticle((prev) =>
            prev && imageMap[prev.id] && !prev.img_url
              ? { ...prev, img_url: imageMap[prev.id] }
              : prev
          );
        } catch (err) {
          // Ignore background poll cancellation/transient failures cleanly.
        }
      }, delayMs)
    );

    return () => {
      controller.abort();
      timers.forEach((timerId) => clearTimeout(timerId));
    };
  }, [missingImageIdsKey]);

  async function runSearch(searchQuery, nextSkip) {
    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
    }
    const controller = new AbortController();
    abortControllerRef.current = controller;

    setLoading(true);
    setError(null);
    setActiveQuery(searchQuery);
    setSkip(nextSkip);
    setSelectedArticle(null);
    setAnalysisLoading(false);
    setAnalysisError(null);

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
      setNewArticlesSaved(
        typeof data.new_articles_saved === 'number' ? data.new_articles_saved : 0
      );
      setSkip(typeof data.skip === 'number' ? data.skip : nextSkip);
      setHasSearched(true);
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

  async function loadArticleAnalysis(article, { force = false } = {}) {
    if (!article || article.id == null) {
      return;
    }
    if (!force && analysisById[article.id]) {
      setAnalysisError(null);
      setAnalysisLoading(false);
      return;
    }

    if (analysisAbortRef.current) {
      analysisAbortRef.current.abort();
    }
    const controller = new AbortController();
    analysisAbortRef.current = controller;

    setAnalysisLoading(true);
    setAnalysisError(null);

    try {
      const result = await analyzeArticle({
        articleId: article.id,
        force,
        signal: controller.signal,
      });
      if (controller.signal.aborted) {
        return;
      }
      setAnalysisById((prev) => ({ ...prev, [article.id]: result }));
    } catch (err) {
      if (err && err.name === 'AbortError') {
        return;
      }
      setAnalysisError(
        err && err.message ? err.message : 'Failed to generate AI analysis.'
      );
    } finally {
      if (analysisAbortRef.current === controller) {
        setAnalysisLoading(false);
      }
    }
  }

  function handleSelectArticle(article) {
    setSelectedArticle(article);
    loadArticleAnalysis(article);
  }

  function handleClosePanel() {
    if (analysisAbortRef.current) {
      analysisAbortRef.current.abort();
    }
    setSelectedArticle(null);
    setAnalysisLoading(false);
    setAnalysisError(null);
  }

  function handleToggleTheme() {
    setTheme((prev) => (prev === 'light' ? 'dark' : 'light'));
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
    if (!activeQuery || loading || skip <= 0) {
      return;
    }
    runSearch(activeQuery, Math.max(0, skip - PAGE_SIZE));
  }

  function handleNextPage() {
    if (!activeQuery || loading || skip + PAGE_SIZE >= totalArticles) {
      return;
    }
    runSearch(activeQuery, skip + PAGE_SIZE);
  }

  function handleRetry() {
    if (!activeQuery || loading) {
      return;
    }
    runSearch(activeQuery, skip);
  }

  const currentPage = Math.floor(skip / PAGE_SIZE) + 1;
  const totalPages = Math.max(1, Math.ceil(totalArticles / PAGE_SIZE));
  const startItem = articles.length > 0 ? skip + 1 : 0;
  const endItem = skip + articles.length;
  const isSplitOpen = Boolean(selectedArticle && articles.length > 0);

  return (
    <div className="App" data-theme={theme}>
      <header className="topbar">
        <div className="topbar-inner">
          <div className="brand-lockup">
            <img src={logo} alt="News Unbiased logo" className="brand-logo" />
            <div className="brand-text">
              <span className="brand-name">News Unbiased</span>
              <span className="brand-tag">Independent News Lens</span>
            </div>
          </div>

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
            <button type="submit" className="search-button" disabled={loading}>
              {loading ? 'Searching...' : 'Search'}
            </button>
          </form>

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
        </div>

        <nav className="topic-ribbon" aria-label="Trending topics">
          <div className="topic-ribbon-inner">
            {SUGGESTED_TOPICS.map((topic) => {
              const isActive =
                activeQuery && activeQuery.toLowerCase() === topic.toLowerCase();
              return (
                <button
                  key={topic}
                  type="button"
                  className={`topic-pill ${isActive ? 'is-active' : ''}`}
                  onClick={() => handleTopicClick(topic)}
                  disabled={loading}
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
                  {newArticlesSaved} new {newArticlesSaved === 1 ? 'article' : 'articles'}{' '}
                  saved
                </span>
              </div>

              <ul className="article-grid">
                {articles.map((article, index) => (
                  <ArticleCard
                    key={article.id || article.link}
                    article={article}
                    index={index}
                    isSelected={Boolean(
                      selectedArticle && selectedArticle.id === article.id
                    )}
                    onSelect={handleSelectArticle}
                  />
                ))}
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
                analysis={analysisById[selectedArticle.id] || null}
                loading={analysisLoading}
                error={analysisError}
                onClose={handleClosePanel}
                onRetry={() => loadArticleAnalysis(selectedArticle)}
                onReanalyze={() => loadArticleAnalysis(selectedArticle, { force: true })}
              />
            )}
          </div>
        )}
      </main>
    </div>
  );
}

export default App;
