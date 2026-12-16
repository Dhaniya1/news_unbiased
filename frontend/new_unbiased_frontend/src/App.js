import { useEffect, useRef, useState } from 'react';
import { analyzeArticle, searchArticles } from './api/newsApi';
import './App.css';

const PAGE_SIZE_OPTIONS = [10, 20, 50];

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

function ArticleCard({ article, onSelect }) {
  const [imgFailed, setImgFailed] = useState(false);
  const source = extractArticleSource(article.title, article.link);
  const imageUrl = extractArticleImage(article);
  const showImage = Boolean(imageUrl && !imgFailed);

  return (
    <li className="article-grid-item">
      <button
        type="button"
        className="article-card article-card-button"
        onClick={() => onSelect(article)}
      >
        <div className="article-media">
          {showImage ? (
            <img
              className="article-image"
              src={imageUrl}
              alt={article.title || 'Article image'}
              loading="lazy"
              onError={() => setImgFailed(true)}
            />
          ) : (
            <div className="article-image-placeholder" aria-hidden="true">
              <svg
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.5"
                className="placeholder-icon"
              >
                <rect x="3" y="4" width="18" height="16" rx="2" />
                <circle cx="8.5" cy="9.5" r="1.5" />
                <path d="M21 15l-5-5L5 20" />
              </svg>
            </div>
          )}
        </div>

        <div className="article-body">
          <h2 className="article-title">{article.title || 'Untitled article'}</h2>

          <div className="article-meta">
            {source && <span className="article-source">{source}</span>}
            <time className="article-date" dateTime={article.published || undefined}>
              {formatPublishedDate(article.published)}
            </time>
          </div>
        </div>
      </button>
    </li>
  );
}

function ArticleModal({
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
    <div
      className="modal-backdrop"
      role="presentation"
      onClick={(event) => {
        if (event.target === event.currentTarget) {
          onClose();
        }
      }}
    >
      <div
        className="modal-card"
        role="dialog"
        aria-modal="true"
        aria-labelledby="modal-article-title"
      >
        <button
          type="button"
          className="modal-close-button"
          onClick={onClose}
          aria-label="Close popup"
        >
          &times;
        </button>

        {showImage && (
          <div className="modal-media">
            <img
              className="modal-image"
              src={imageUrl}
              alt={article.title || 'Article image'}
              onError={() => setImgFailed(true)}
            />
          </div>
        )}

        <div className="modal-body">
          <div className="article-meta">
            {source && <span className="article-source">{source}</span>}
            <time className="article-date" dateTime={article.published || undefined}>
              {formatPublishedDate(article.published)}
            </time>
          </div>

          <h2 id="modal-article-title" className="modal-title">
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
                      {analysis.bias_leaning} ({leaningScore > 0 ? `+${leaningScore}` : leaningScore})
                    </strong>
                  </div>
                  <div className="leaning-track" aria-label={`Political leaning: ${analysis.bias_leaning}`}>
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

          <div className="modal-footer">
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
      </div>
    </div>
  );
}

function App() {
  const [queryInput, setQueryInput] = useState('');
  const [activeQuery, setActiveQuery] = useState('');
  const [skip, setSkip] = useState(0);
  const [limit, setLimit] = useState(20);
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
    return () => {
      if (abortControllerRef.current) {
        abortControllerRef.current.abort();
      }
      if (analysisAbortRef.current) {
        analysisAbortRef.current.abort();
      }
    };
  }, []);

  async function runSearch(searchQuery, nextSkip, nextLimit) {
    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
    }
    const controller = new AbortController();
    abortControllerRef.current = controller;

    setLoading(true);
    setError(null);
    setActiveQuery(searchQuery);
    setSkip(nextSkip);
    setLimit(nextLimit);

    try {
      const data = await searchArticles({
        query: searchQuery,
        skip: nextSkip,
        limit: nextLimit,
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
      setLimit(typeof data.limit === 'number' ? data.limit : nextLimit);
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

  function handleCloseModal() {
    if (analysisAbortRef.current) {
      analysisAbortRef.current.abort();
    }
    setSelectedArticle(null);
    setAnalysisLoading(false);
    setAnalysisError(null);
  }

  function handleSubmit(event) {
    event.preventDefault();
    const cleaned = queryInput.trim();
    if (!cleaned) {
      setError('Please enter a search query.');
      return;
    }
    runSearch(cleaned, 0, limit);
  }

  function handleLimitChange(event) {
    const nextLimit = Number(event.target.value);
    setLimit(nextLimit);
    if (activeQuery) {
      runSearch(activeQuery, 0, nextLimit);
    }
  }

  function handlePreviousPage() {
    if (!activeQuery || loading || skip <= 0) {
      return;
    }
    runSearch(activeQuery, Math.max(0, skip - limit), limit);
  }

  function handleNextPage() {
    if (!activeQuery || loading || skip + limit >= totalArticles) {
      return;
    }
    runSearch(activeQuery, skip + limit, limit);
  }

  function handleRetry() {
    if (!activeQuery || loading) {
      return;
    }
    runSearch(activeQuery, skip, limit);
  }

  const currentPage = Math.floor(skip / limit) + 1;
  const totalPages = Math.max(1, Math.ceil(totalArticles / limit));
  const startItem = articles.length > 0 ? skip + 1 : 0;
  const endItem = skip + articles.length;

  return (
    <div className="App">
      <header className="App-header">
        <div className="header-inner">
          <h1 className="brand-title">News Unbiased</h1>
          <p className="brand-subtitle">
            Search live news coverage aggregated from Google News RSS
          </p>

          <form className="search-form" onSubmit={handleSubmit} role="search">
            <label htmlFor="search-query" className="sr-only">
              Search news topics
            </label>
            <input
              id="search-query"
              type="search"
              className="search-input"
              placeholder="Search topics (e.g. India, technology, climate)..."
              value={queryInput}
              onChange={(event) => setQueryInput(event.target.value)}
            />

            <label htmlFor="page-limit" className="limit-label">
              Per page
              <select
                id="page-limit"
                className="limit-select"
                value={limit}
                onChange={handleLimitChange}
                disabled={loading}
              >
                {PAGE_SIZE_OPTIONS.map((option) => (
                  <option key={option} value={option}>
                    {option}
                  </option>
                ))}
              </select>
            </label>

            <button type="submit" className="search-button" disabled={loading}>
              {loading ? 'Searching...' : 'Search'}
            </button>
          </form>
        </div>
      </header>

      <main className="main-content">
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
          <div className="empty-state">
            Enter a topic above to search and browse the latest articles.
          </div>
        )}

        {!loading && !error && hasSearched && articles.length === 0 && (
          <div className="empty-state">
            No articles found for &ldquo;{activeQuery}&rdquo;. Try a different search term.
          </div>
        )}

        {articles.length > 0 && (
          <>
            <div className="results-summary">
              <span>
                Showing {startItem}&ndash;{endItem} of {totalArticles} results for{' '}
                <strong>&ldquo;{activeQuery}&rdquo;</strong>
              </span>
              <span className="saved-badge">
                {newArticlesSaved} new {newArticlesSaved === 1 ? 'article' : 'articles'} saved
              </span>
            </div>

            <ul className="article-grid">
              {articles.map((article) => (
                <ArticleCard
                  key={article.id || article.link}
                  article={article}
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
                disabled={loading || skip + limit >= totalArticles}
              >
                Next
              </button>
            </nav>
          </>
        )}
      </main>

      {selectedArticle && (
        <ArticleModal
          article={selectedArticle}
          analysis={analysisById[selectedArticle.id] || null}
          loading={analysisLoading}
          error={analysisError}
          onClose={handleCloseModal}
          onRetry={() => loadArticleAnalysis(selectedArticle)}
          onReanalyze={() => loadArticleAnalysis(selectedArticle, { force: true })}
        />
      )}
    </div>
  );
}

export default App;
