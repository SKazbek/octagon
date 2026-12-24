/* ОКТАГОН — интерфейсные сценарии: поиск, меню, избранное, обратный отсчёт. */
(function () {
  'use strict';

  var doc = document;
  var $ = function (sel, root) { return (root || doc).querySelector(sel); };
  var $$ = function (sel, root) { return Array.prototype.slice.call((root || doc).querySelectorAll(sel)); };

  /* ------------------------------------------------------------------ *
   *  Шапка и мобильное меню
   * ------------------------------------------------------------------ */
  var header = $('#site-header');
  if (header) {
    var onScroll = function () {
      header.classList.toggle('is-scrolled', window.scrollY > 8);
    };
    window.addEventListener('scroll', onScroll, { passive: true });
    onScroll();
  }

  var navToggle = $('[data-nav-toggle]');
  var mainNav = $('#main-nav');
  if (navToggle && mainNav) {
    navToggle.addEventListener('click', function () {
      var open = mainNav.classList.toggle('is-open');
      navToggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    });
    $$('a', mainNav).forEach(function (a) {
      a.addEventListener('click', function () {
        mainNav.classList.remove('is-open');
        navToggle.setAttribute('aria-expanded', 'false');
      });
    });
  }

  /* ------------------------------------------------------------------ *
   *  Поиск бойцов (оверлей)
   * ------------------------------------------------------------------ */
  var overlay = $('#search-overlay');
  var input = $('#search-input');
  var resultsBox = $('#search-results');
  var hint = $('#search-hint');
  var defaultHint = hint ? hint.textContent : '';
  var activeIndex = -1;
  var controller = null;
  var timer = null;
  var lastFocus = null;

  function escapeHtml(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function initialsOf(name) {
    var parts = String(name || '').trim().split(/\s+/).filter(Boolean);
    if (!parts.length) return '?';
    if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
    return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
  }

  function openSearch() {
    if (!overlay) return;
    lastFocus = doc.activeElement;
    overlay.hidden = false;
    doc.body.style.overflow = 'hidden';
    window.setTimeout(function () { if (input) input.focus(); }, 30);
  }

  function closeSearch() {
    if (!overlay || overlay.hidden) return;
    overlay.hidden = true;
    doc.body.style.overflow = '';
    if (lastFocus && typeof lastFocus.focus === 'function') lastFocus.focus();
  }

  $$('[data-search-open]').forEach(function (btn) {
    btn.addEventListener('click', function (e) { e.preventDefault(); openSearch(); });
  });
  $$('[data-search-close]').forEach(function (btn) {
    btn.addEventListener('click', closeSearch);
  });
  doc.addEventListener('keydown', function (e) {
    var target = e.target || {};
    var typing = /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName || '') || target.isContentEditable;
    if (e.key === '/' && !typing && !e.ctrlKey && !e.metaKey && !e.altKey) {
      e.preventDefault();
      openSearch();
    } else if ((e.key === 'k' || e.key === 'K') && (e.ctrlKey || e.metaKey)) {
      e.preventDefault();
      openSearch();
    } else if (e.key === 'Escape') {
      closeSearch();
    }
  });

  function setActive(index) {
    var items = $$('.search-result', resultsBox);
    if (!items.length) { activeIndex = -1; return; }
    activeIndex = (index + items.length) % items.length;
    items.forEach(function (el, i) {
      el.classList.toggle('is-active', i === activeIndex);
      if (i === activeIndex && el.scrollIntoView) el.scrollIntoView({ block: 'nearest' });
    });
  }

  function renderResults(data, query) {
    if (!resultsBox) return;
    var items = (data && data.items) || [];
    activeIndex = -1;
    if (!items.length) {
      resultsBox.innerHTML = '<div class="search-empty">По запросу <strong>«' + escapeHtml(query) + '»</strong> никого не нашли.<br>Попробуйте фамилию латиницей или проверьте написание.</div>';
      return;
    }
    resultsBox.innerHTML = items.map(function (item) {
      var photo = item.photo ? '<img class="portrait__img" src="' + escapeHtml(item.photo) + '" alt="" referrerpolicy="no-referrer" onerror="this.classList.add(\'is-broken\');this.parentElement.classList.remove(\'has-photo\')">' : '';
      var badge = item.badge ? '<span class="badge badge--' + escapeHtml(item.badge_kind || 'rank') + ' badge--sm">' + escapeHtml(item.badge) + '</span>' : '';
      var nick = item.nickname ? '«' + escapeHtml(item.nickname) + '» · ' : '';
      return '<a class="search-result" role="option" href="' + escapeHtml(item.url) + '">' +
        '<span class="portrait search-result__portrait' + (photo ? ' has-photo' : '') + '"><span class="portrait__initials" aria-hidden="true">' + escapeHtml(initialsOf(item.name)) + '</span>' + photo + '</span>' +
        '<span class="search-result__info"><span class="search-result__name">' + escapeHtml(item.name) + '</span>' +
        '<span class="search-result__meta">' + nick + escapeHtml(item.division || '') + '</span></span>' +
        '<span class="search-result__side"><span class="search-result__record">' + escapeHtml(item.record || '') + '</span>' + badge + '</span>' +
        '</a>';
    }).join('');
  }

  function runSearch(query) {
    if (!resultsBox) return;
    if (controller) controller.abort();
    resultsBox.innerHTML = '<div class="search-loading">Ищем бойца…</div>';
    if (hint) hint.textContent = defaultHint;
    controller = ('AbortController' in window) ? new AbortController() : null;
    fetch('/api/search?limit=8&q=' + encodeURIComponent(query), controller ? { signal: controller.signal } : undefined)
      .then(function (res) { if (!res.ok) throw new Error('HTTP ' + res.status); return res.json(); })
      .then(function (data) { renderResults(data, query); })
      .catch(function (err) {
        if (err && err.name === 'AbortError') return;
        resultsBox.innerHTML = '<div class="search-empty">Не удалось выполнить поиск. Проверьте соединение с сервером.</div>';
      });
  }

  if (input && resultsBox) {
    input.addEventListener('input', function () {
      var query = input.value.trim();
      window.clearTimeout(timer);
      activeIndex = -1;
      if (query.length < 2) {
        if (controller) controller.abort();
        resultsBox.innerHTML = '';
        if (hint) hint.textContent = defaultHint;
        return;
      }
      timer = window.setTimeout(function () { runSearch(query); }, 170);
    });

    input.addEventListener('keydown', function (e) {
      var items = $$('.search-result', resultsBox);
      if (e.key === 'ArrowDown') {
        if (!items.length) return;
        e.preventDefault();
        setActive(activeIndex + 1);
      } else if (e.key === 'ArrowUp') {
        if (!items.length) return;
        e.preventDefault();
        setActive(activeIndex - 1);
      } else if (e.key === 'Enter') {
        if (!items.length) return;
        e.preventDefault();
        var target = items[activeIndex >= 0 ? activeIndex : 0];
        if (target && target.href) window.location.href = target.href;
      }
    });
  }

  /* ------------------------------------------------------------------ *
   *  Фильтры каталога: авто-отправка при смене select
   * ------------------------------------------------------------------ */
  var filtersForm = $('#fighters-filters');
  if (filtersForm) {
    $$('select[data-autosubmit]', filtersForm).forEach(function (select) {
      select.addEventListener('change', function () {
        // При смене фильтра возвращаемся на первую страницу.
        var pageInput = filtersForm.querySelector('input[name="page"]');
        if (pageInput) pageInput.remove();
        filtersForm.submit();
      });
    });
  }

  /* ------------------------------------------------------------------ *
   *  Избранные бойцы (localStorage)
   * ------------------------------------------------------------------ */
  var FAV_KEY = 'octagon_favorites_v1';
  function readFavorites() {
    try {
      var raw = window.localStorage.getItem(FAV_KEY);
      var parsed = raw ? JSON.parse(raw) : {};
      return parsed && typeof parsed === 'object' ? parsed : {};
    } catch (err) { return {}; }
  }
  function writeFavorites(map) {
    try { window.localStorage.setItem(FAV_KEY, JSON.stringify(map)); } catch (err) { /* приватный режим */ }
  }
  $$('[data-favorite]').forEach(function (btn) {
    var slug = btn.getAttribute('data-favorite');
    var label = $('[data-favorite-label]', btn);
    function sync() {
      var active = Boolean(readFavorites()[slug]);
      btn.classList.toggle('is-active', active);
      btn.setAttribute('aria-pressed', active ? 'true' : 'false');
      if (label) label.textContent = active ? 'В избранном' : 'В избранное';
      btn.title = active ? 'Убрать из избранных (сохраняется в браузере)' : 'Сохранить бойца в избранное (в этом браузере)';
    }
    btn.addEventListener('click', function () {
      var map = readFavorites();
      if (map[slug]) delete map[slug];
      else map[slug] = { name: btn.getAttribute('data-favorite-name') || slug, added: Date.now() };
      writeFavorites(map);
      sync();
    });
    sync();
  });

  /* ------------------------------------------------------------------ *
   *  Обратный отсчёт до события
   * ------------------------------------------------------------------ */
  var countdown = $('[data-countdown]');
  if (countdown) {
    var targetTs = parseInt(countdown.getAttribute('data-countdown') || '0', 10);
    var cells = {
      days: $('[data-cd-days]', countdown),
      hours: $('[data-cd-hours]', countdown),
      mins: $('[data-cd-mins]', countdown),
      secs: $('[data-cd-secs]', countdown)
    };
    var title = $('.countdown__title', countdown);
    var pad = function (n) { return String(n).padStart(2, '0'); };
    var tick = function () {
      var diff = targetTs * 1000 - Date.now();
      if (diff <= 0) {
        Object.keys(cells).forEach(function (key) { if (cells[key]) cells[key].textContent = '00'; });
        if (title) title.textContent = 'Турнир уже стартовал';
        window.clearInterval(countdownTimer);
        return;
      }
      var totalSec = Math.floor(diff / 1000);
      var days = Math.floor(totalSec / 86400);
      var hours = Math.floor((totalSec % 86400) / 3600);
      var mins = Math.floor((totalSec % 3600) / 60);
      var secs = totalSec % 60;
      if (cells.days) cells.days.textContent = pad(days);
      if (cells.hours) cells.hours.textContent = pad(hours);
      if (cells.mins) cells.mins.textContent = pad(mins);
      if (cells.secs) cells.secs.textContent = pad(secs);
    };
    tick();
    var countdownTimer = window.setInterval(tick, 1000);
  }

  /* ------------------------------------------------------------------ *
   *  Подсветка активного раздела в навигации рейтингов
   * ------------------------------------------------------------------ */
  var rankNavLinks = $$('.rankings-nav a');
  if (rankNavLinks.length && 'IntersectionObserver' in window) {
    var byId = {};
    rankNavLinks.forEach(function (a) {
      var id = (a.getAttribute('href') || '').replace(/^#/, '');
      if (id) byId[id] = a;
    });
    var visible = new Set();
    var observer = new IntersectionObserver(function (entries) {
      entries.forEach(function (entry) {
        if (entry.isIntersecting) visible.add(entry.target.id);
        else visible.delete(entry.target.id);
      });
      // Берём самый верхний видимый раздел.
      var firstId = null;
      Object.keys(byId).forEach(function (id) {
        if (firstId === null && visible.has(id)) firstId = id;
      });
      rankNavLinks.forEach(function (a) {
        var id = (a.getAttribute('href') || '').replace(/^#/, '');
        a.classList.toggle('is-current', id === firstId);
      });
    }, { rootMargin: '-100px 0px -60% 0px', threshold: 0 });
    Object.keys(byId).forEach(function (id) {
      var el = doc.getElementById(id);
      if (el) observer.observe(el);
    });
  }
})();
