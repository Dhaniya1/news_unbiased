import { useEffect, useRef, useState } from 'react';

const COUNTRY_NAMES = {
  IN: 'India',
  UK: 'United Kingdom',
  US: 'United States',
  CA: 'Canada',
  DE: 'Germany',
  FR: 'France',
  INTL: 'International',
};

export function ViewModeToggle({ viewMode, onChange }) {
  return (
    <div className="view-mode-toggle" role="group" aria-label="Viewing mode">
      <button
        type="button"
        className={`view-mode-btn ${viewMode === 'cards' ? 'is-active' : ''}`}
        aria-label="Comfortable Card View"
        title="Comfortable Card View"
        aria-pressed={viewMode === 'cards'}
        onClick={() => onChange('cards')}
      >
        <svg viewBox="0 0 20 20" width="16" height="16" fill="currentColor" aria-hidden="true">
          <rect x="2" y="2" width="7" height="7" rx="1.5" />
          <rect x="11" y="2" width="7" height="7" rx="1.5" />
          <rect x="2" y="11" width="7" height="7" rx="1.5" />
          <rect x="11" y="11" width="7" height="7" rx="1.5" />
        </svg>
      </button>
      <button
        type="button"
        className={`view-mode-btn ${viewMode === 'list' ? 'is-active' : ''}`}
        aria-label="Compact List View"
        title="Compact List View"
        aria-pressed={viewMode === 'list'}
        onClick={() => onChange('list')}
      >
        <svg viewBox="0 0 20 20" width="16" height="16" fill="currentColor" aria-hidden="true">
          <rect x="2" y="3" width="4" height="4" rx="1" />
          <rect x="8" y="4" width="10" height="2" rx="1" />
          <rect x="2" y="8.5" width="4" height="4" rx="1" />
          <rect x="8" y="9.5" width="10" height="2" rx="1" />
          <rect x="2" y="14" width="4" height="4" rx="1" />
          <rect x="8" y="15" width="10" height="2" rx="1" />
        </svg>
      </button>
      <button
        type="button"
        className={`view-mode-btn ${viewMode === 'headlines' ? 'is-active' : ''}`}
        aria-label="Headline-Only View"
        title="Headline-Only View"
        aria-pressed={viewMode === 'headlines'}
        onClick={() => onChange('headlines')}
      >
        <svg viewBox="0 0 20 20" width="16" height="16" fill="currentColor" aria-hidden="true">
          <rect x="2" y="4" width="16" height="2.2" rx="1" />
          <rect x="2" y="9" width="13" height="2.2" rx="1" />
          <rect x="2" y="14" width="15" height="2.2" rx="1" />
        </svg>
      </button>
    </div>
  );
}

export function FilterSortBar({
  filters,
  onChangeFilters,
  onResetFilters,
  availablePublishers = [],
  availableCountries = [],
  allowRelevance = false,
}) {
  const [mobileOpen, setMobileOpen] = useState(false);
  const [pubMenuOpen, setPubMenuOpen] = useState(false);
  const pubWrapRef = useRef(null);

  useEffect(() => {
    function handleOutside(evt) {
      if (pubWrapRef.current && !pubWrapRef.current.contains(evt.target)) {
        setPubMenuOpen(false);
      }
    }
    document.addEventListener('mousedown', handleOutside);
    return () => document.removeEventListener('mousedown', handleOutside);
  }, []);

  const selectedPubs = Array.isArray(filters.publishers) ? filters.publishers : [];
  const activeCount =
    (selectedPubs.length > 0 ? 1 : 0) +
    (filters.country ? 1 : 0) +
    (filters.dateRange ? 1 : 0) +
    (filters.hasImage ? 1 : 0) +
    (filters.hasAnalysis ? 1 : 0) +
    (filters.sort && filters.sort !== 'newest' ? 1 : 0);

  function togglePublisher(name) {
    const exists = selectedPubs.includes(name);
    const next = exists
      ? selectedPubs.filter((p) => p !== name)
      : [...selectedPubs, name];
    onChangeFilters({ ...filters, publishers: next });
  }

  return (
    <div className="filter-bar-wrap">
      <div className="filter-bar-mobile-header">
        <button
          type="button"
          className="filter-mobile-toggle"
          aria-expanded={mobileOpen}
          onClick={() => setMobileOpen((prev) => !prev)}
        >
          Filters{activeCount > 0 ? ` (${activeCount})` : ''}
        </button>
        {activeCount > 0 && (
          <button
            type="button"
            className="filter-clear-btn"
            onClick={onResetFilters}
          >
            Clear all
          </button>
        )}
      </div>

      <div className={`filter-controls-row ${mobileOpen ? 'is-mobile-open' : ''}`}>
        <div className="filter-pub-popover-wrap" ref={pubWrapRef}>
          <button
            type="button"
            className={`filter-control-btn ${selectedPubs.length > 0 ? 'is-active' : ''}`}
            aria-expanded={pubMenuOpen}
            onClick={() => setPubMenuOpen((prev) => !prev)}
          >
            Publisher{selectedPubs.length > 0 ? ` (${selectedPubs.length})` : ''}
          </button>
          {pubMenuOpen && (
            <div className="filter-pub-popover" role="group" aria-label="Select publishers">
              {availablePublishers.length === 0 ? (
                <p className="filter-popover-empty">No publishers listed yet.</p>
              ) : (
                availablePublishers.map((pub) => (
                  <label key={pub} className="filter-pub-option">
                    <input
                      type="checkbox"
                      checked={selectedPubs.includes(pub)}
                      onChange={() => togglePublisher(pub)}
                    />
                    <span>{pub}</span>
                  </label>
                ))
              )}
            </div>
          )}
        </div>

        <select
          className={`filter-select ${filters.country ? 'is-active' : ''}`}
          aria-label="Publisher country"
          title="Filter by publisher country of origin (not event location)"
          value={filters.country || ''}
          onChange={(e) => onChangeFilters({ ...filters, country: e.target.value })}
        >
          <option value="">Any publisher country</option>
          {(availableCountries.length > 0
            ? availableCountries
            : ['IN', 'UK', 'US', 'CA', 'DE', 'FR', 'INTL']
          ).map((code) => (
            <option key={code} value={code}>
              {COUNTRY_NAMES[code] || code}
            </option>
          ))}
        </select>

        <select
          className={`filter-select ${filters.dateRange ? 'is-active' : ''}`}
          aria-label="Date range"
          value={filters.dateRange || ''}
          onChange={(e) => {
            const val = e.target.value;
            onChangeFilters({
              ...filters,
              dateRange: val,
              dateFrom: val === 'custom' ? filters.dateFrom : '',
              dateTo: val === 'custom' ? filters.dateTo : '',
            });
          }}
        >
          <option value="">Any date</option>
          <option value="today">Today</option>
          <option value="24h">Last 24 hours</option>
          <option value="7d">Last 7 days</option>
          <option value="30d">Last 30 days</option>
          <option value="custom">Custom range</option>
        </select>

        {filters.dateRange === 'custom' && (
          <div className="filter-custom-dates">
            <input
              type="date"
              className="filter-date-input"
              aria-label="From date"
              value={filters.dateFrom || ''}
              onChange={(e) => onChangeFilters({ ...filters, dateFrom: e.target.value })}
            />
            <span className="filter-date-sep">to</span>
            <input
              type="date"
              className="filter-date-input"
              aria-label="To date"
              value={filters.dateTo || ''}
              onChange={(e) => onChangeFilters({ ...filters, dateTo: e.target.value })}
            />
          </div>
        )}

        <label className={`filter-chip-toggle ${filters.hasImage ? 'is-active' : ''}`}>
          <input
            type="checkbox"
            checked={Boolean(filters.hasImage)}
            onChange={(e) => onChangeFilters({ ...filters, hasImage: e.target.checked })}
          />
          <span>With images</span>
        </label>

        <label className={`filter-chip-toggle ${filters.hasAnalysis ? 'is-active' : ''}`}>
          <input
            type="checkbox"
            checked={Boolean(filters.hasAnalysis)}
            onChange={(e) => onChangeFilters({ ...filters, hasAnalysis: e.target.checked })}
          />
          <span>AI analyzed</span>
        </label>

        <select
          className="filter-select filter-sort-select"
          aria-label="Sort articles"
          value={filters.sort || 'newest'}
          onChange={(e) => onChangeFilters({ ...filters, sort: e.target.value })}
        >
          <option value="newest">Newest first</option>
          <option value="oldest">Oldest first</option>
          <option value="most_covered">Most covered</option>
          <option value="publisher">Publisher (A–Z)</option>
          {allowRelevance && <option value="relevance">Most relevant</option>}
        </select>

        {activeCount > 0 && (
          <button
            type="button"
            className="filter-clear-btn filter-clear-desktop"
            onClick={onResetFilters}
          >
            Clear all
          </button>
        )}
      </div>

      {activeCount > 0 && (
        <div className="active-filter-pills" aria-label="Active filters">
          {selectedPubs.map((pub) => (
            <button
              key={pub}
              type="button"
              className="active-filter-pill"
              onClick={() => togglePublisher(pub)}
            >
              {pub} ×
            </button>
          ))}
          {filters.country && (
            <button
              type="button"
              className="active-filter-pill"
              onClick={() => onChangeFilters({ ...filters, country: '' })}
            >
              Publisher: {COUNTRY_NAMES[filters.country] || filters.country} ×
            </button>
          )}
          {filters.dateRange && (
            <button
              type="button"
              className="active-filter-pill"
              onClick={() =>
                onChangeFilters({ ...filters, dateRange: '', dateFrom: '', dateTo: '' })
              }
            >
              Date: {filters.dateRange} ×
            </button>
          )}
          {filters.hasImage && (
            <button
              type="button"
              className="active-filter-pill"
              onClick={() => onChangeFilters({ ...filters, hasImage: false })}
            >
              With images ×
            </button>
          )}
          {filters.hasAnalysis && (
            <button
              type="button"
              className="active-filter-pill"
              onClick={() => onChangeFilters({ ...filters, hasAnalysis: false })}
            >
              AI analyzed ×
            </button>
          )}
          {filters.sort && filters.sort !== 'newest' && (
            <button
              type="button"
              className="active-filter-pill"
              onClick={() => onChangeFilters({ ...filters, sort: 'newest' })}
            >
              Sort: {filters.sort.replace('_', ' ')} ×
            </button>
          )}
        </div>
      )}
    </div>
  );
}
