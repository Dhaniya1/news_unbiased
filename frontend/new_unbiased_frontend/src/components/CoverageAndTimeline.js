import { useCallback, useEffect, useRef, useState } from 'react';
import {
  fetchArticleCoverage,
  fetchOrGenerateTimeline,
  fetchTimelineById,
} from '../api/newsApi';

function formatShortTimestamp(raw) {
  if (!raw) {
    return 'Date unavailable';
  }
  const dt = new Date(raw);
  if (Number.isNaN(dt.getTime())) {
    return String(raw);
  }
  return dt.toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
  });
}

export function CoverageDiversitySection({ article }) {
  const articleLink = article && article.link ? article.link.trim() : '';
  const [coverage, setCoverage] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [expanded, setExpanded] = useState(false);

  useEffect(() => {
    if (!articleLink) {
      setCoverage(null);
      setError(null);
      setLoading(false);
      return undefined;
    }
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    setExpanded(false);

    fetchArticleCoverage({ article, signal: controller.signal })
      .then((data) => {
        if (!controller.signal.aborted) {
          setCoverage(data);
        }
      })
      .catch((err) => {
        if (!controller.signal.aborted && (!err || err.name !== 'AbortError')) {
          setError(err && err.message ? err.message : 'Unable to load coverage diversity.');
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) {
          setLoading(false);
        }
      });

    return () => controller.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [articleLink]);

  if (!articleLink) {
    return null;
  }

  return (
    <section className="analysis-section coverage-section" aria-label="Coverage Diversity">
      <div className="analysis-header-row">
        <h3 className="analysis-heading">Coverage Diversity</h3>
        {coverage && coverage.last_updated && (
          <span className="coverage-updated">
            Updated {formatShortTimestamp(coverage.last_updated)}
          </span>
        )}
      </div>

      {loading && (
        <div className="coverage-status" role="status">
          Checking coverage across publishers...
        </div>
      )}

      {error && !loading && (
        <p className="coverage-error" role="alert">{error}</p>
      )}

      {coverage && !loading && (
        <div className="coverage-body">
          {coverage.limited_coverage ? (
            <p className="coverage-limited-note" role="status">
              Limited independent coverage available — {coverage.total_articles}{' '}
              {coverage.total_articles === 1 ? 'article' : 'articles'} from{' '}
              {coverage.distinct_parent_organizations}{' '}
              {coverage.distinct_parent_organizations === 1
                ? 'parent media organization'
                : 'parent media organizations'}{' '}
              found in current feeds.
            </p>
          ) : (
            <div className="coverage-metrics-grid">
              <div className="coverage-stat">
                <strong>{coverage.related_article_count}</strong>
                <span>related {coverage.related_article_count === 1 ? 'article' : 'articles'}</span>
              </div>
              <div className="coverage-stat">
                <strong>{coverage.distinct_publishers}</strong>
                <span>distinct {coverage.distinct_publishers === 1 ? 'publisher' : 'publishers'}</span>
              </div>
              <div className="coverage-stat">
                <strong>{coverage.distinct_parent_organizations}</strong>
                <span>parent {coverage.distinct_parent_organizations === 1 ? 'org' : 'orgs'}</span>
              </div>
              <div className="coverage-stat">
                <strong>{coverage.indian_publishers}</strong>
                <span>Indian</span>
              </div>
              <div className="coverage-stat">
                <strong>{coverage.international_publishers}</strong>
                <span>international</span>
              </div>
            </div>
          )}

          {Array.isArray(coverage.country_distribution) && coverage.country_distribution.length > 0 && (
            <div className="coverage-chip-row" aria-label="Publisher country distribution">
              {coverage.country_distribution.map((c) => (
                <span key={c.country_code} className="coverage-chip">
                  {c.country_name}: {c.publisher_count}
                </span>
              ))}
            </div>
          )}

          {Array.isArray(coverage.publishers) && coverage.publishers.length > 0 && (
            <div className="coverage-publishers-row" aria-label="Covering publishers">
              {coverage.publishers.map((pub) => (
                <span
                  key={`${pub.name}-${pub.country_code}`}
                  className="coverage-pub-pill"
                  title={
                    pub.ownership_known && pub.parent_organization !== pub.name
                      ? `Parent organization: ${pub.parent_organization} (${pub.country_name})`
                      : `Publisher country: ${pub.country_name}`
                  }
                >
                  {pub.name}
                  {pub.article_count > 1 ? ` (${pub.article_count})` : ''}
                </span>
              ))}
            </div>
          )}

          <p className="coverage-disclaimer">{coverage.notice}</p>

          {Array.isArray(coverage.related_articles) && coverage.related_articles.length > 0 && (
            <div className="coverage-related-wrap">
              <button
                type="button"
                className="coverage-toggle-button"
                aria-expanded={expanded}
                onClick={() => setExpanded((prev) => !prev)}
              >
                {expanded
                  ? 'Hide related articles'
                  : `View ${coverage.related_articles.length} related ${
                      coverage.related_articles.length === 1 ? 'article' : 'articles'
                    }`}
              </button>
              {expanded && (
                <ul className="coverage-related-list">
                  {coverage.related_articles.map((rel) => (
                    <li key={rel.link} className="coverage-related-item">
                      <a
                        href={rel.link}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="coverage-related-link"
                      >
                        {rel.title}
                      </a>
                      <span className="coverage-related-meta">
                        {rel.source} · {rel.country_name}
                        {rel.published ? ` · ${formatShortTimestamp(rel.published)}` : ''}
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </div>
      )}
    </section>
  );
}

export function StoryTimelineSection({
  article,
  isSignedIn = false,
  authToken = null,
  onRequireAuth = null,
}) {
  const articleLink = article && article.link ? article.link.trim() : '';
  const [timeline, setTimeline] = useState(null);
  const [loading, setLoading] = useState(false);
  const [aiLoading, setAiLoading] = useState(false);
  const [error, setError] = useState(null);
  const [expandedEventIds, setExpandedEventIds] = useState({});
  const pollTimerRef = useRef(null);
  const abortRef = useRef(null);

  const stopPolling = useCallback(() => {
    if (pollTimerRef.current) {
      clearTimeout(pollTimerRef.current);
      pollTimerRef.current = null;
    }
    if (abortRef.current) {
      abortRef.current.abort();
      abortRef.current = null;
    }
  }, []);

  useEffect(() => {
    stopPolling();
    if (!articleLink) {
      setTimeline(null);
      setError(null);
      setLoading(false);
      setAiLoading(false);
      return undefined;
    }

    const controller = new AbortController();
    abortRef.current = controller;
    setLoading(true);
    setError(null);
    setAiLoading(false);
    setExpandedEventIds({});

    fetchOrGenerateTimeline({
      article,
      generateContext: false,
      token: authToken,
      signal: controller.signal,
    })
      .then((data) => {
        if (!controller.signal.aborted) {
          setTimeline(data);
          // Expand newest event by default for immediate context.
          if (data && Array.isArray(data.events) && data.events.length > 0) {
            const latestEvt = data.events[data.events.length - 1];
            if (latestEvt && latestEvt.event_id) {
              setExpandedEventIds({ [latestEvt.event_id]: true });
            }
          }
        }
      })
      .catch((err) => {
        if (!controller.signal.aborted && (!err || err.name !== 'AbortError')) {
          setError(err && err.message ? err.message : 'Unable to load story timeline.');
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) {
          setLoading(false);
        }
      });

    return () => {
      stopPolling();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [articleLink, stopPolling]);

  const pollTimeline = useCallback(
    (articleId, attemptsLeft = 18) => {
      if (!articleId || !authToken || attemptsLeft <= 0) {
        setAiLoading(false);
        return;
      }
      pollTimerRef.current = setTimeout(async () => {
        try {
          const data = await fetchTimelineById({ articleId, token: authToken });
          if (data.status === 'completed') {
            setTimeline(data);
            setAiLoading(false);
            return;
          }
          if (data.status === 'failed') {
            setError(data.error_message || 'Story context generation failed.');
            setAiLoading(false);
            return;
          }
          pollTimeline(articleId, attemptsLeft - 1);
        } catch (err) {
          setError(err && err.message ? err.message : 'Failed checking timeline status.');
          setAiLoading(false);
        }
      }, 2000);
    },
    [authToken]
  );

  async function handleGenerateAiContext() {
    if (!isSignedIn || !authToken) {
      if (onRequireAuth) {
        onRequireAuth();
      }
      return;
    }
    setError(null);
    setAiLoading(true);
    try {
      const data = await fetchOrGenerateTimeline({
        article,
        generateContext: true,
        token: authToken,
      });
      setTimeline(data);
      if (data.status === 'pending' && data.article_id) {
        pollTimeline(data.article_id);
      } else {
        setAiLoading(false);
      }
    } catch (err) {
      setError(err && err.message ? err.message : 'Unable to generate story context.');
      setAiLoading(false);
    }
  }

  function toggleEvent(eventId) {
    setExpandedEventIds((prev) => ({
      ...prev,
      [eventId]: !prev[eventId],
    }));
  }

  if (!articleLink) {
    return null;
  }

  const events = timeline && Array.isArray(timeline.events) ? timeline.events : [];
  const ctx = timeline && timeline.context ? timeline.context : null;
  const hasContext = Boolean(
    ctx &&
      (ctx.what_happened ||
        ctx.why_it_matters ||
        ctx.what_happened_previously ||
        ctx.what_changed_recently ||
        ctx.what_to_watch_next)
  );

  return (
    <section className="analysis-section timeline-section" aria-label="Story Timeline and Context">
      <div className="analysis-header-row">
        <h3 className="analysis-heading">Story Timeline &amp; Context</h3>
        {timeline && !timeline.insufficient_data && !timeline.has_ai_context && !aiLoading && (
          <button
            type="button"
            className="comparison-refresh-button"
            onClick={handleGenerateAiContext}
          >
            Generate AI Context
          </button>
        )}
      </div>

      {loading && (
        <div className="coverage-status" role="status">
          Building chronological timeline from collected reports...
        </div>
      )}

      {aiLoading && (
        <div className="status-banner status-loading" role="status" aria-live="polite">
          Generating source-backed story context with Gemini...
        </div>
      )}

      {error && (
        <p className="coverage-error" role="alert">{error}</p>
      )}

      {timeline && !loading && (
        <>
          {timeline.insufficient_data && (
            <p className="coverage-limited-note">
              {timeline.notice ||
                'Insufficient related developments available to build a multi-step story timeline.'}
            </p>
          )}

          {hasContext && (
            <div className="timeline-context-card">
              {ctx.what_happened && (
                <div className="timeline-context-row">
                  <strong>What happened:</strong> {ctx.what_happened}
                </div>
              )}
              {ctx.why_it_matters && (
                <div className="timeline-context-row">
                  <strong>Why it matters:</strong> {ctx.why_it_matters}
                </div>
              )}
              {ctx.what_happened_previously && (
                <div className="timeline-context-row">
                  <strong>Previously:</strong> {ctx.what_happened_previously}
                </div>
              )}
              {ctx.what_changed_recently && (
                <div className="timeline-context-row">
                  <strong>What changed recently:</strong> {ctx.what_changed_recently}
                </div>
              )}
              {ctx.what_to_watch_next && (
                <div className="timeline-context-row">
                  <strong>What to watch next:</strong> {ctx.what_to_watch_next}
                </div>
              )}
              {Array.isArray(ctx.unresolved_questions) && ctx.unresolved_questions.length > 0 && (
                <div className="timeline-context-row">
                  <strong>Unresolved questions:</strong>
                  <ul className="timeline-questions-list">
                    {ctx.unresolved_questions.map((q, idx) => (
                      <li key={idx}>{q}</li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          )}

          {events.length > 0 && (
            <ol className="story-timeline-list">
              {[...events].reverse().map((evt) => {
                const isExpanded = Boolean(expandedEventIds[evt.event_id]);
                return (
                  <li
                    key={evt.event_id}
                    className={`story-timeline-item ${evt.is_latest ? 'is-latest' : ''}`}
                  >
                    <span className="timeline-dot" aria-hidden="true" />
                    <div className="timeline-item-card">
                      <button
                        type="button"
                        className="timeline-item-header"
                        aria-expanded={isExpanded}
                        onClick={() => toggleEvent(evt.event_id)}
                      >
                        <div className="timeline-item-meta">
                          <time className="timeline-item-date">
                            {formatShortTimestamp(evt.timestamp)}
                          </time>
                          {evt.is_latest && (
                            <span className="timeline-badge is-latest">Latest</span>
                          )}
                          <span className="timeline-badge">
                            {evt.confirmation_status === 'multiple_sources'
                              ? 'Multi-source'
                              : 'Single source'}
                          </span>
                          <span className="timeline-badge is-subtle">
                            {evt.development_type === 'initial'
                              ? 'Initial'
                              : evt.development_type === 'update'
                              ? 'Update'
                              : 'Development'}
                          </span>
                        </div>
                        <span className="timeline-item-headline">{evt.headline}</span>
                      </button>

                      {isExpanded && (
                        <div className="timeline-item-body">
                          {evt.summary && <p className="timeline-item-summary">{evt.summary}</p>}
                          {evt.what_changed && (
                            <p className="timeline-item-detail">
                              <strong>Changed:</strong> {evt.what_changed}
                            </p>
                          )}
                          {evt.why_it_matters && (
                            <p className="timeline-item-detail">
                              <strong>Why it matters:</strong> {evt.why_it_matters}
                            </p>
                          )}
                          {Array.isArray(evt.supporting_articles) &&
                            evt.supporting_articles.length > 0 && (
                              <ul className="timeline-sources-list">
                                {evt.supporting_articles.map((src) => (
                                  <li key={src.link}>
                                    <a
                                      href={src.link}
                                      target="_blank"
                                      rel="noopener noreferrer"
                                    >
                                      {src.source}: {src.title}
                                    </a>
                                  </li>
                                ))}
                              </ul>
                            )}
                        </div>
                      )}
                    </div>
                  </li>
                );
              })}
            </ol>
          )}
        </>
      )}
    </section>
  );
}
