/* MRKT Telegram Mini App Client — native Telegram dark minimalism, zero emoji, zero innerHTML, zero inline styles. */
(function () {
  const NANO = 1_000_000_000;
  const SVG_NS = 'http://www.w3.org/2000/svg';
  const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
  if (tg) {
    try {
      tg.ready();
      tg.expand();
    } catch (_) {
      // Ignore outside Telegram host.
    }
  }

  const I18N = {
    en: {
      hdr_parse: 'Scan',
      nav_market: 'Market', nav_offers: 'Offers', nav_giveaways: 'Giveaways', nav_activity: 'Activity', nav_profile: 'My Gifts',
      buy_now: 'Buy now', auctions: 'Auctions', all_gifts: 'All gifts', listed: 'listed',
      search_ph: 'Search id or model', backdrop: 'Backdrop', sync_ton: 'Sync TON',
      deposit: 'Deposit TON', withdraw: 'Withdraw', parser_title: 'NFT Scanner',
      incoming: 'Incoming offers', outgoing: 'Outgoing offers', accept: 'Accept', decline: 'Decline', cancel: 'Cancel',
      participate: 'Join giveaway', joined: 'Joined', view_gift: 'View gift', draw_winner: 'Draw winner',
      ref_title: 'Referrals (20% fee share)', copy_ref: 'Copy link', my_gifts: 'My gifts',
      escrow: 'Escrow', trades: 'Trades', ref_earned: 'Earned', empty_gifts: 'No gifts match these filters.',
      fair_badge: 'SHA-256 verified',
    },
    ru: {
      hdr_parse: 'Парсер',
      nav_market: 'Маркет', nav_offers: 'Офферы', nav_giveaways: 'Розыгрыши', nav_activity: 'Активность', nav_profile: 'Инвентарь',
      buy_now: 'Купить', auctions: 'Аукционы', all_gifts: 'Все гифты', listed: 'лотов',
      search_ph: 'Поиск по id или модели', backdrop: 'Фон', sync_ton: 'Синк TON',
      deposit: 'Пополнить TON', withdraw: 'Вывести', parser_title: 'Парсер NFT',
      incoming: 'Входящие офферы', outgoing: 'Исходящие офферы', accept: 'Принять', decline: 'Отклонить', cancel: 'Отменить',
      participate: 'Участвовать', joined: 'Вы участвуете', view_gift: 'Открыть', draw_winner: 'Выбрать победителя',
      ref_title: 'Рефералка (20% с комиссии)', copy_ref: 'Скопировать', my_gifts: 'Мои гифты',
      escrow: 'Эскроу', trades: 'Сделки', ref_earned: 'Доход', empty_gifts: 'По этим фильтрам ничего не найдено.',
      fair_badge: 'Проверка SHA-256',
    },
  };

  const state = {
    lang: localStorage.getItem('mrkt_lang') === 'ru' ? 'ru' : 'en',
    tab: 'market',
    mode: 'fixed',
    collection: 'all',
    backdrop: 'all',
    sort: 'rarity',
    search: '',
    activityFilter: 'all',
    config: {
      demo_mode: true,
      market_fee_bps: 500,
      referral_fee_share_bps: 2000,
      min_withdraw_ton_nano: NANO,
      stars_to_nanoton_rate: 10_000_000,
      ton_configured: false,
      cryptobot_configured: false,
      stars_configured: false,
    },
    rate: { available: false, usd_micro_per_ton: null, usd_display: null, diff_24h: '' },
    me: null,
    collections: [],
    marketItems: [],
    offers: { incoming: [], outgoing: [] },
    giveaways: [],
    activity: [],
    cart: new Set(),
    depositTab: 'ton',
    depositTonPreset: 5,
    parserTab: 'tme',
  };

  function t(key) {
    return (I18N[state.lang] && I18N[state.lang][key]) || I18N.en[key] || key;
  }

  function ico(name, cls) {
    return window.MRKTArtwork.createUiIcon(name, cls || 'ui-ico');
  }

  function el(tag, attrs, children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v === undefined || v === null || v === false) continue;
        if (k === 'className') node.className = String(v);
        else if (k === 'text') node.textContent = String(v);
        else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2).toLowerCase(), v);
        else node.setAttribute(k, String(v));
      }
    }
    if (children) {
      for (const ch of children) {
        if (ch === null || ch === undefined || ch === false) continue;
        node.appendChild(typeof ch === 'string' ? document.createTextNode(ch) : ch);
      }
    }
    return node;
  }

  function clear(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function fmtTon(nano) {
    const val = Number(nano || 0) / NANO;
    return val >= 100 ? val.toFixed(1) : val.toFixed(2);
  }

  function fmtUsd(nano) {
    if (!state.rate || !state.rate.available || !state.rate.usd_micro_per_ton) return '';
    const usd = (Number(nano || 0) / NANO) * (Number(state.rate.usd_micro_per_ton) / 1_000_000);
    return `$${usd.toFixed(usd >= 100 ? 0 : 2)}`;
  }

  function fmtRarity(bps) {
    return `${(Number(bps || 0) / 100).toFixed(1)}%`;
  }

  function fmtCountdown(endsAt) {
    if (!endsAt) return '';
    const diff = Math.max(0, endsAt - Math.floor(Date.now() / 1000));
    if (diff === 0) return 'Ended';
    const h = Math.floor(diff / 3600);
    const m = Math.floor((diff % 3600) / 60);
    return h >= 24 ? `${Math.floor(h / 24)}d ${h % 24}h` : `${h}h ${m}m`;
  }

  function tonToNano(raw) {
    const cleaned = String(raw || '').trim().replace(',', '.');
    if (!/^\d+(\.\d{1,9})?$/.test(cleaned)) return null;
    const [whole, frac = ''] = cleaned.split('.');
    return Number(whole) * NANO + Number(frac.padEnd(9, '0'));
  }

  function tonNode(nano, prefix, suffix) {
    return el('span', { className: 'ton-inline' }, [
      prefix ? `${prefix} ` : null,
      ico('ton', 'ui-ico-ton'),
      fmtTon(nano),
      suffix ? ` ${suffix}` : null,
    ]);
  }

  function safeExternalUrl(url) {
    const s = String(url || '').trim();
    return s.startsWith('https://') ? s : '';
  }

  let toastTimer = null;
  function showToast(msg) {
    const box = document.getElementById('toast');
    box.textContent = msg;
    box.classList.remove('hidden');
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => box.classList.add('hidden'), 2600);
  }

  function openDialog(id, title, bodyChildren) {
    const dlg = document.getElementById(id);
    dlg.querySelector('h2').textContent = title;
    const body = dlg.querySelector('.dialog-body');
    clear(body);
    for (const ch of bodyChildren) {
      if (ch) body.appendChild(ch);
    }
    if (!dlg.open) dlg.showModal();
  }

  function closeDialog(id) {
    const dlg = document.getElementById(id);
    if (dlg && dlg.open) dlg.close();
  }

  function authHeaders() {
    const headers = { 'Content-Type': 'application/json' };
    if (tg && tg.initData) headers['X-Telegram-Init-Data'] = tg.initData;
    else if (state.config.demo_mode) headers['X-Demo-User'] = '777001';
    return headers;
  }

  async function api(path, options) {
    const opts = Object.assign({ method: 'GET' }, options);
    opts.headers = Object.assign({}, authHeaders(), opts.headers || {});
    const resp = await fetch(path, opts);
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);
    return data;
  }

  function backdropClass(name) {
    const slug = String(name || '')
      .toLowerCase()
      .trim()
      .replace(/[^a-z0-9]+/g, '-')
      .replace(/^-|-$/g, '');
    const allowed = new Set([
      'onyx-black', 'cyberpunk', 'midnight-blue', 'emerald', 'crimson', 'gold-dust', 'lavender', 'sapphire',
    ]);
    if (allowed.has(slug)) return `bd-${slug}`;
    if (slug.includes('black') || slug.includes('onyx') || slug.includes('midnight')) return 'bd-onyx-black';
    if (slug.includes('green') || slug.includes('emerald') || slug.includes('shamrock')) return 'bd-emerald';
    if (slug.includes('red') || slug.includes('crimson') || slug.includes('ruby')) return 'bd-crimson';
    if (slug.includes('gold') || slug.includes('amber') || slug.includes('orange') || slug.includes('yellow')) return 'bd-gold-dust';
    if (slug.includes('purple') || slug.includes('violet') || slug.includes('lavender') || slug.includes('plum')) return 'bd-lavender';
    if (slug.includes('blue') || slug.includes('navy') || slug.includes('cobalt')) return 'bd-midnight-blue';
    if (slug.includes('sky') || slug.includes('sapphire') || slug.includes('cyan') || slug.includes('ice')) return 'bd-sapphire';
    return 'bd-default';
  }

  function createGiftMedia(imageUrl, iconKey, altText) {
    const safeUrl = safeExternalUrl(imageUrl);
    if (!safeUrl) return window.MRKTArtwork.createGiftIcon(iconKey);
    const img = el('img', { className: 'gift-img', src: safeUrl, alt: altText || 'NFT Gift' });
    img.addEventListener('error', () => {
      if (img.parentNode) img.parentNode.replaceChild(window.MRKTArtwork.createGiftIcon(iconKey), img);
    }, { once: true });
    return img;
  }

  function createSparklineSvg(points) {
    const svg = document.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 320 76');
    svg.setAttribute('class', 'spark-svg');
    const vals = points.map((p) => Number(p.amount_nano) / NANO);
    const min = Math.min(...vals);
    const max = Math.max(...vals);
    const span = Math.max(0.01, max - min);
    const coords = vals.map((v, i) => {
      const x = vals.length === 1 ? 160 : 10 + (i / (vals.length - 1)) * 300;
      const y = 64 - ((v - min) / span) * 48;
      return `${x.toFixed(1)},${y.toFixed(1)}`;
    });

    const area = document.createElementNS(SVG_NS, 'polygon');
    area.setAttribute('points', `10,70 ${coords.join(' ')} 310,70`);
    area.setAttribute('fill', 'rgba(0,136,204,0.14)');
    svg.appendChild(area);

    const line = document.createElementNS(SVG_NS, 'polyline');
    line.setAttribute('points', coords.join(' '));
    line.setAttribute('fill', 'none');
    line.setAttribute('stroke', '#2AABEE');
    line.setAttribute('stroke-width', '2');
    line.setAttribute('stroke-linejoin', 'round');
    line.setAttribute('stroke-linecap', 'round');
    svg.appendChild(line);

    vals.forEach((_v, i) => {
      const [cx, cy] = coords[i].split(',');
      const dot = document.createElementNS(SVG_NS, 'circle');
      dot.setAttribute('cx', cx);
      dot.setAttribute('cy', cy);
      dot.setAttribute('r', '2.8');
      dot.setAttribute('fill', '#F5F5F7');
      svg.appendChild(dot);
    });
    return svg;
  }

  function applyI18nChrome() {
    document.querySelectorAll('[data-i18n]').forEach((node) => {
      node.textContent = t(node.dataset.i18n);
    });
    const langBtn = document.getElementById('lang-btn');
    if (langBtn) langBtn.textContent = state.lang === 'en' ? 'RU' : 'EN';
  }

  function updateChrome() {
    applyI18nChrome();
    document.getElementById('header-balance').textContent = state.me ? fmtTon(state.me.balance_nano) : '0.00';
    const rateEl = document.getElementById('header-rate');
    if (rateEl) {
      rateEl.textContent = state.rate && state.rate.available
        ? `TON $${state.rate.usd_display} ${state.rate.diff_24h || ''}`.trim()
        : 'Gifts on TON';
    }
    const cartBtn = document.getElementById('cart-btn');
    document.getElementById('cart-count').textContent = String(state.cart.size);
    cartBtn.classList.toggle('hidden', state.cart.size === 0);

    const incCount = (state.offers.incoming || []).length;
    const badge = document.getElementById('offers-badge');
    badge.textContent = String(incCount);
    badge.classList.toggle('hidden', incCount === 0);

    document.querySelectorAll('.tab-btn').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.tab === state.tab);
    });
  }

  async function refreshCore() {
    try {
      const [cfg, me, colls, offers, rate] = await Promise.all([
        api('/api/config'),
        api('/api/me'),
        api('/api/collections'),
        api('/api/offers'),
        api('/api/rates').catch(() => ({ available: false })),
      ]);
      state.config = cfg;
      state.me = me;
      state.collections = colls.items || [];
      state.offers = offers;
      state.rate = rate;
      updateChrome();
    } catch (err) {
      showToast(err.message);
    }
  }

  async function refreshActiveTab() {
    await refreshCore();
    if (state.tab === 'market') {
      const qs = new URLSearchParams({
        collection: state.collection,
        kind: state.mode,
        backdrop: state.backdrop,
        sort: state.sort,
      });
      if (state.search.trim()) qs.set('search', state.search.trim());
      const res = await api(`/api/market?${qs.toString()}`);
      state.marketItems = res.items || [];
    } else if (state.tab === 'giveaways') {
      const res = await api('/api/giveaways');
      state.giveaways = res.items || [];
    } else if (state.tab === 'activity') {
      const res = await api(`/api/activity?event_type=${encodeURIComponent(state.activityFilter)}`);
      state.activity = res.items || [];
    }
    render();
  }

  // ---- Gift Detail Dialog ----

  async function openGiftDetail(giftId) {
    try {
      const g = await api(`/api/gifts/${giftId}`);
      const hist = await api(`/api/collections/${encodeURIComponent(g.collection_slug)}/history`).catch(() => ({ items: [] }));
      const isMine = state.me && g.owner_tg_id === state.me.tg_id;

      const artBox = el('div', { className: `gift-art art-detail ${backdropClass(g.backdrop)}` }, [
        el('div', { className: 'art-badge-top', text: `#${g.gift_number}` }),
        createGiftMedia(g.image_url, g.icon_key, `${g.collection_name} #${g.gift_number}`),
      ]);

      const extRow = el('div', { className: 'btn-row' }, [
        safeExternalUrl(g.tme_url)
          ? el('a', { className: 'ext-link', href: safeExternalUrl(g.tme_url), target: '_blank', rel: 'noopener noreferrer' }, ['t.me/nft', ico('external', 'ui-ico-sm')])
          : null,
        g.nft_address
          ? el('a', { className: 'ext-link', href: `https://tonviewer.com/${encodeURIComponent(g.nft_address)}`, target: '_blank', rel: 'noopener noreferrer' }, ['Tonviewer', ico('external', 'ui-ico-sm')])
          : g.contract_address
            ? el('a', { className: 'ext-link', href: `https://tonviewer.com/${encodeURIComponent(g.contract_address)}`, target: '_blank', rel: 'noopener noreferrer' }, ['Collection', ico('external', 'ui-ico-sm')])
            : null,
      ]);

      const traits = el('div', { className: 'trait-grid' }, [
        el('div', { className: 'trait-box' }, [
          el('div', { className: 'trait-lbl', text: 'Model' }),
          el('div', { className: 'trait-val', text: g.model }),
          el('div', { className: 'trait-rar', text: fmtRarity(g.model_rarity_bps) }),
        ]),
        el('div', { className: 'trait-box' }, [
          el('div', { className: 'trait-lbl', text: 'Backdrop' }),
          el('div', { className: 'trait-val', text: g.backdrop }),
          el('div', { className: 'trait-rar', text: fmtRarity(g.backdrop_rarity_bps) }),
        ]),
        el('div', { className: 'trait-box' }, [
          el('div', { className: 'trait-lbl', text: 'Symbol' }),
          el('div', { className: 'trait-val', text: g.symbol }),
          el('div', { className: 'trait-rar', text: fmtRarity(g.symbol_rarity_bps) }),
        ]),
      ]);

      const sparkBox = (hist.items || []).length >= 2
        ? el('div', { className: 'spark-wrap' }, [
            el('div', { className: 'panel-head' }, [
              el('span', { className: 'list-sub', text: `${g.collection_name} price history` }),
              el('span', { className: 'badge', text: `${hist.items.length} sales` }),
            ]),
            createSparklineSvg(hist.items),
          ])
        : null;

      const actions = [];
      if (g.listing_id && g.listing_kind === 'fixed' && !isMine) {
        actions.push(
          el('button', {
            type: 'button',
            className: 'buy-btn',
            onClick: async () => {
              try {
                await api('/api/buy', { method: 'POST', body: JSON.stringify({ listing_id: g.listing_id }) });
                state.cart.delete(g.listing_id);
                closeDialog('gift-dialog');
                showToast(`Purchased ${g.collection_name} #${g.gift_number}`);
                await refreshActiveTab();
              } catch (err) {
                showToast(err.message);
              }
            },
          }, [tonNode(g.listing_price_nano, t('buy_now'), fmtUsd(g.listing_price_nano))]),
        );
      }

      if (g.listing_id && g.listing_kind === 'auction' && !isMine) {
        const minBidNano = g.highest_bid_nano > 0
          ? Number(g.highest_bid_nano) + Number(g.min_step_nano)
          : Number(g.listing_price_nano);
        const bidInput = el('input', { className: 'input', type: 'text', value: fmtTon(minBidNano), 'aria-label': 'Bid amount TON' });
        actions.push(
          el('div', { className: 'panel' }, [
            el('div', { className: 'list-sub' }, [`Ends in ${fmtCountdown(g.listing_ends_at)}, min `, tonNode(minBidNano)]),
            el('div', { className: 'btn-row' }, [
              bidInput,
              el('button', {
                type: 'button',
                className: 'buy-btn auc',
                text: 'Place bid',
                onClick: async () => {
                  const nano = tonToNano(bidInput.value);
                  if (!nano) return showToast('Enter valid TON amount');
                  try {
                    await api(`/api/auctions/${g.listing_id}/bid`, { method: 'POST', body: JSON.stringify({ amount_nano: nano }) });
                    closeDialog('gift-dialog');
                    showToast('Bid placed');
                    await refreshActiveTab();
                  } catch (err) { showToast(err.message); }
                },
              }),
            ]),
          ]),
        );
      }

      if (!isMine && g.status !== 'giveaway' && g.status !== 'withdrawing') {
        const offerInput = el('input', {
          className: 'input',
          type: 'text',
          placeholder: fmtTon(Math.max(100_000_000, Math.floor((g.collection_floor_nano || 2 * NANO) * 0.85))),
        });
        actions.push(
          el('div', { className: 'panel' }, [
            el('div', { className: 'list-sub' }, ['Offer in escrow, floor ', tonNode(g.collection_floor_nano)]),
            el('div', { className: 'btn-row' }, [
              offerInput,
              el('button', {
                type: 'button',
                className: 'buy-btn secondary',
                text: 'Send offer',
                onClick: async () => {
                  const nano = tonToNano(offerInput.value);
                  if (!nano) return showToast('Enter valid TON amount');
                  try {
                    await api('/api/offers', { method: 'POST', body: JSON.stringify({ gift_id: g.id, amount_nano: nano }) });
                    closeDialog('gift-dialog');
                    showToast('Offer placed in escrow');
                    await refreshActiveTab();
                  } catch (err) { showToast(err.message); }
                },
              }),
            ]),
          ]),
        );
      }

      const offersList = (g.offers || []).length > 0
        ? el('div', { className: 'panel' }, [
            el('div', { className: 'panel-title', text: `Open offers (${g.offers.length})` }),
            ...(g.offers || []).map((o) =>
              el('div', { className: 'list-item' }, [
                el('div', { className: 'list-main' }, [
                  el('div', { className: 'list-title' }, [tonNode(o.amount_nano, '', 'TON')]),
                  el('div', { className: 'list-sub', text: o.buyer_username ? `@${o.buyer_username}` : o.buyer_name }),
                ]),
                isMine
                  ? el('button', {
                      type: 'button',
                      className: 'buy-btn success sm',
                      text: t('accept'),
                      onClick: async () => {
                        try {
                          await api(`/api/offers/${o.id}/accept`, { method: 'POST' });
                          closeDialog('gift-dialog');
                          showToast('Offer accepted');
                          await refreshActiveTab();
                        } catch (err) { showToast(err.message); }
                      },
                    })
                  : null,
              ]),
            ),
          ])
        : null;

      openDialog('gift-dialog', `${g.collection_name} #${g.gift_number}`, [
        artBox,
        el('div', { className: 'panel-head' }, [
          el('span', { className: 'badge', text: `Owner ${g.owner_username ? '@' + g.owner_username : g.owner_name}` }),
          el('span', { className: 'badge' }, ['Floor ', tonNode(g.collection_floor_nano)]),
        ]),
        extRow,
        traits,
        sparkBox,
        ...actions,
        offersList,
      ]);
    } catch (err) {
      showToast(err.message);
    }
  }

  // ---- Cart Sweep Dialog ----

  function openCartSweepDialog() {
    const selected = state.marketItems.filter((i) => state.cart.has(i.listing_id));
    if (selected.length === 0) {
      state.cart.clear();
      updateChrome();
      return;
    }
    const totalNano = selected.reduce((acc, i) => acc + Number(i.price_nano), 0);
    openDialog('action-dialog', `Cart (${selected.length})`, [
      el('div', { className: 'list-sub', text: 'Atomic all-or-nothing checkout in a single database transaction.' }),
      ...selected.map((it) =>
        el('div', { className: 'list-item' }, [
          el('div', { className: `mini-thumb ${backdropClass(it.backdrop)}` }, [
            createGiftMedia(it.image_url, it.icon_key, it.collection_name),
          ]),
          el('div', { className: 'list-main' }, [
            el('div', { className: 'list-title', text: `${it.collection_name} #${it.gift_number}` }),
            el('div', { className: 'list-sub' }, [tonNode(it.price_nano, '', fmtUsd(it.price_nano))]),
          ]),
          el('button', {
            type: 'button',
            className: 'icon-close',
            'aria-label': 'Remove from cart',
            onClick: () => {
              state.cart.delete(it.listing_id);
              updateChrome();
              closeDialog('action-dialog');
              if (state.cart.size > 0) openCartSweepDialog();
            },
          }, [ico('close', 'ui-ico-sm')]),
        ]),
      ),
      el('div', { className: 'panel-head' }, [
        el('strong', { text: 'Total' }),
        el('strong', null, [tonNode(totalNano, '', fmtUsd(totalNano))]),
      ]),
      el('button', {
        type: 'button',
        className: 'buy-btn primary-light',
        onClick: async () => {
          try {
            const res = await api('/api/cart/sweep', {
              method: 'POST',
              body: JSON.stringify({ listing_ids: selected.map((s) => s.listing_id) }),
            });
            state.cart.clear();
            closeDialog('action-dialog');
            showToast(`Purchased ${res.count} gifts`);
            await refreshActiveTab();
          } catch (err) { showToast(err.message); }
        },
      }, [tonNode(totalNano, 'Sweep all')]),
    ]);
  }

  // ---- Deposit Modal (TON + QR / CryptoBot / Stars / History) ----

  async function openDepositDialog(initialTab) {
    if (initialTab) state.depositTab = initialTab;
    const bodyNodes = [];

    bodyNodes.push(
      el('div', { className: 'sub-tabs' }, [
        el('button', { type: 'button', className: state.depositTab === 'ton' ? 'active' : '', text: 'TON', onClick: () => void openDepositDialog('ton') }),
        el('button', { type: 'button', className: state.depositTab === 'cryptobot' ? 'active' : '', text: 'CryptoBot', onClick: () => void openDepositDialog('cryptobot') }),
        el('button', { type: 'button', className: state.depositTab === 'stars' ? 'active' : '', onClick: () => void openDepositDialog('stars') }, [ico('star', 'ui-ico-sm'), 'Stars']),
        el('button', { type: 'button', className: state.depositTab === 'history' ? 'active' : '', text: 'History', onClick: () => void openDepositDialog('history') }),
      ]),
    );

    try {
      if (state.depositTab === 'ton') {
        const amtNano = state.depositTonPreset * NANO;
        const info = await api(`/api/wallet/deposit-info?amount_nano=${amtNano}`);
        bodyNodes.push(
          el('div', { className: 'preset-row' }, [5, 10, 25, 50].map((v) =>
            el('button', {
              type: 'button',
              className: state.depositTonPreset === v ? 'preset-chip active' : 'preset-chip',
              text: `${v} TON`,
              onClick: () => { state.depositTonPreset = v; void openDepositDialog('ton'); },
            }),
          )),
          el('div', { className: 'qr-wrap' }, [
            el('img', {
              className: 'qr-img',
              src: `/api/wallet/deposit-qr?amount_nano=${amtNano}`,
              alt: `TON QR for ${state.depositTonPreset} TON`,
            }),
          ]),
          el('a', {
            className: 'ext-link primary',
            href: info.tonkeeper_url,
            target: '_blank',
            rel: 'noopener noreferrer',
          }, [`Open Tonkeeper (${state.depositTonPreset} TON)`, ico('external', 'ui-ico-sm')]),
          el('div', { className: 'field' }, [
            el('label', { text: info.configured ? 'Deposit address' : 'Deposit address (set MERCHANT_TON_ADDRESS)' }),
            el('div', { className: 'mono-box', text: info.address }),
          ]),
          el('div', { className: 'field' }, [
            el('label', { text: 'Memo (required)' }),
            el('div', { className: 'mono-box', text: info.memo }),
          ]),
          el('div', { className: 'btn-row' }, [
            el('button', {
              type: 'button',
              className: 'buy-btn secondary sm',
              onClick: async () => {
                try { await navigator.clipboard.writeText(info.memo); showToast('Memo copied'); }
                catch (_) { showToast('Copy failed'); }
              },
            }, [ico('copy', 'ui-ico-sm'), 'Copy memo']),
            el('button', {
              type: 'button',
              className: 'buy-btn secondary sm',
              text: 'Check deposit',
              onClick: async () => {
                try {
                  const res = await api('/api/wallet/check-ton', { method: 'POST' });
                  showToast(res.configured ? `Credited ${res.credited} deposit(s)` : res.message);
                  if (res.credited > 0) await refreshActiveTab();
                } catch (err) { showToast(err.message); }
              },
            }),
          ]),
        );
      } else if (state.depositTab === 'cryptobot') {
        const amtIn = el('input', { className: 'input', value: '5.00', placeholder: 'Amount in TON' });
        bodyNodes.push(
          el('div', { className: 'list-sub', text: 'Crypto Pay API invoice with HMAC-SHA256 webhook verification.' }),
          !state.config.cryptobot_configured
            ? el('div', { className: 'notice-box', text: 'Set CRYPTOBOT_API_TOKEN in .env to enable live CryptoBot invoices.' })
            : null,
          el('div', { className: 'field' }, [el('label', { text: 'Amount (TON)' }), amtIn]),
          el('button', {
            type: 'button',
            className: 'buy-btn',
            text: 'Create CryptoBot invoice',
            onClick: async () => {
              const nano = tonToNano(amtIn.value);
              if (!nano) return showToast('Enter valid TON amount');
              try {
                const inv = await api('/api/wallet/cryptobot/invoice', {
                  method: 'POST',
                  body: JSON.stringify({ amount_nano: nano }),
                });
                showToast(`Invoice #${inv.invoice_id} created`);
                if (inv.pay_url) window.open(inv.pay_url, '_blank', 'noopener,noreferrer');
                await openDepositDialog('history');
              } catch (err) { showToast(err.message); }
            },
          }),
        );
      } else if (state.depositTab === 'stars') {
        const rateNano = Number(state.config.stars_to_nanoton_rate || 10_000_000);
        const starsIn = el('input', { className: 'input', type: 'number', value: '100', min: '1', max: '25000' });
        const previewLbl = el('div', { className: 'list-sub' }, ['100 Stars = ', tonNode(100 * rateNano, '', 'TON')]);
        const updatePreview = (s) => {
          clear(previewLbl);
          previewLbl.appendChild(document.createTextNode(`${s} Stars = `));
          previewLbl.appendChild(tonNode(s * rateNano, '', 'TON'));
        };
        starsIn.addEventListener('input', () => updatePreview(Math.max(0, Number(starsIn.value) || 0)));
        bodyNodes.push(
          el('div', { className: 'list-sub', text: 'Native Telegram Stars invoice link (XTR).' }),
          !state.config.stars_configured
            ? el('div', { className: 'notice-box', text: 'Set BOT_TOKEN in .env and start mrkt-bot to accept live Stars.' })
            : null,
          el('div', { className: 'preset-row cols-3' }, [100, 500, 1000].map((s) =>
            el('button', {
              type: 'button',
              className: 'preset-chip',
              onClick: () => { starsIn.value = String(s); updatePreview(s); },
            }, [ico('star', 'ui-ico-sm'), String(s)]),
          )),
          el('div', { className: 'field' }, [el('label', { text: 'Stars amount (XTR)' }), starsIn]),
          previewLbl,
          el('button', {
            type: 'button',
            className: 'buy-btn auc',
            text: 'Pay with Stars',
            onClick: async () => {
              const s = Number(starsIn.value) || 0;
              if (s < 1) return showToast('Enter valid Stars amount');
              try {
                const inv = await api('/api/wallet/stars/invoice', {
                  method: 'POST',
                  body: JSON.stringify({ stars_amount: s }),
                });
                if (tg && typeof tg.openInvoice === 'function' && inv.pay_url) {
                  tg.openInvoice(inv.pay_url, () => void refreshActiveTab());
                } else if (inv.pay_url) {
                  window.open(inv.pay_url, '_blank', 'noopener,noreferrer');
                }
                showToast(`Stars invoice #${inv.invoice_id} created`);
              } catch (err) { showToast(err.message); }
            },
          }),
        );
      } else {
        const res = await api('/api/wallet/transactions');
        const items = res.items || [];
        if (items.length === 0) {
          bodyNodes.push(el('div', { className: 'empty', text: 'No wallet transactions yet.' }));
        } else {
          items.forEach((tx) => {
            const stCls = tx.status === 'paid' || tx.status === 'sent' ? 'green' : tx.status === 'pending' ? 'amber' : 'red';
            const sign = tx.kind === 'withdraw' ? '-' : '+';
            bodyNodes.push(
              el('div', { className: 'tx-row' }, [
                el('div', { className: 'list-main' }, [
                  el('div', { className: 'list-title', text: `${tx.provider.toUpperCase()} ${tx.kind}` }),
                  el('div', { className: 'list-sub', text: `${tx.ref}, ${new Date(tx.created_at * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}` }),
                ]),
                el('div', { className: 'act-right' }, [
                  el('span', { className: 'act-amount' }, [tonNode(tx.amount_nano, sign)]),
                  el('span', { className: `badge ${stCls}`, text: tx.status }),
                ]),
              ]),
            );
          });
        }
      }
      openDialog('action-dialog', t('deposit'), bodyNodes);
    } catch (err) {
      showToast(err.message);
    }
  }

  // ---- NFT Scanner & Parser Modal ----

  function openParserDialog(initialTab) {
    if (initialTab) state.parserTab = initialTab;
    const bodyNodes = [];

    bodyNodes.push(
      el('div', { className: 'sub-tabs cols-3' }, [
        el('button', { type: 'button', className: state.parserTab === 'tme' ? 'active' : '', text: 't.me/nft', onClick: () => openParserDialog('tme') }),
        el('button', { type: 'button', className: state.parserTab === 'sync' ? 'active' : '', text: 'TON sync', onClick: () => openParserDialog('sync') }),
        el('button', { type: 'button', className: state.parserTab === 'wallet' ? 'active' : '', text: 'Wallet scan', onClick: () => openParserDialog('wallet') }),
      ]),
    );

    const resultHost = el('div', { className: 'field' });

    if (state.parserTab === 'tme') {
      const linkIn = el('input', {
        className: 'input',
        placeholder: 'https://t.me/nft/PlushPepe-1',
        value: 'https://t.me/nft/PlushPepe-1',
      });
      const renderParsed = (nft) => {
        clear(resultHost);
        const listPriceIn = el('input', { className: 'input', placeholder: 'List price (TON)' });
        resultHost.appendChild(
          el('div', { className: 'parse-preview' }, [
            el('div', { className: 'offer-card-top' }, [
              el('div', { className: `mini-thumb thumb-lg ${backdropClass(nft.backdrop)}` }, [
                createGiftMedia(nft.image_url, 'pepe', nft.title),
              ]),
              el('div', { className: 'list-main' }, [
                el('div', { className: 'list-title', text: nft.title }),
                el('div', { className: 'list-sub', text: `Owner: ${nft.owner_name || 'Hidden'} (${nft.issued}/${nft.supply})` }),
              ]),
            ]),
            el('div', { className: 'trait-grid' }, [
              el('div', { className: 'trait-box' }, [
                el('div', { className: 'trait-lbl', text: 'Model' }),
                el('div', { className: 'trait-val', text: nft.model }),
                el('div', { className: 'trait-rar', text: fmtRarity(nft.model_rarity_bps) }),
              ]),
              el('div', { className: 'trait-box' }, [
                el('div', { className: 'trait-lbl', text: 'Backdrop' }),
                el('div', { className: 'trait-val', text: nft.backdrop }),
                el('div', { className: 'trait-rar', text: fmtRarity(nft.backdrop_rarity_bps) }),
              ]),
              el('div', { className: 'trait-box' }, [
                el('div', { className: 'trait-lbl', text: 'Symbol' }),
                el('div', { className: 'trait-val', text: nft.symbol }),
                el('div', { className: 'trait-rar', text: fmtRarity(nft.symbol_rarity_bps) }),
              ]),
            ]),
            state.me && state.me.is_admin
              ? el('div', { className: 'btn-row' }, [
                  listPriceIn,
                  el('button', {
                    type: 'button',
                    className: 'buy-btn primary-light sm',
                    text: 'Import NFT',
                    onClick: async () => {
                      const rawP = listPriceIn.value.trim();
                      const nano = rawP ? tonToNano(rawP) : null;
                      if (rawP && !nano) return showToast('Invalid price');
                      try {
                        const res = await api('/api/parser/import-tme', {
                          method: 'POST',
                          body: JSON.stringify({ url: nft.tme_url, list_price_nano: nano }),
                        });
                        showToast(res.created ? `Imported ${nft.title}` : `Updated ${nft.title}`);
                        await refreshActiveTab();
                      } catch (err) { showToast(err.message); }
                    },
                  }),
                ])
              : el('div', { className: 'list-sub', text: 'Preview only (admin required to import in production).' }),
          ]),
        );
      };

      const doPreview = async () => {
        clear(resultHost);
        resultHost.appendChild(el('div', { className: 'list-sub', text: 'Fetching from t.me/nft...' }));
        try {
          const nft = await api('/api/parser/preview-tme', {
            method: 'POST',
            body: JSON.stringify({ url: linkIn.value.trim() }),
          });
          renderParsed(nft);
        } catch (err) {
          clear(resultHost);
          resultHost.appendChild(el('div', { className: 'notice-box', text: err.message }));
        }
      };

      bodyNodes.push(
        el('div', { className: 'list-sub', text: 'Parse live gift metadata directly from https://t.me/nft.' }),
        el('div', { className: 'quick-chips' }, ['PlushPepe-1', 'DurovsCap-1', 'AstralShard-1', 'PreciousPeach-1'].map((code) =>
          el('button', {
            type: 'button',
            className: 'quick-chip',
            text: code,
            onClick: () => { linkIn.value = `https://t.me/nft/${code}`; void doPreview(); },
          }),
        )),
        el('div', { className: 'btn-row' }, [
          linkIn,
          el('button', { type: 'button', className: 'buy-btn', text: 'Parse', onClick: () => void doPreview() }),
        ]),
        resultHost,
      );
    } else if (state.parserTab === 'sync') {
      const collSel = el('select', { className: 'select' }, [
        el('option', { value: 'all', text: 'All 10 collections' }),
        ...state.collections.map((c) => el('option', { value: c.slug, text: `${c.name} (${(c.contract_address || '').slice(0, 10)})` })),
      ]);
      const importChk = el('input', { type: 'checkbox', id: 'sync-import-chk' });
      bodyNodes.push(
        el('div', { className: 'list-sub', text: 'Fetch on-chain NFT metadata and 500x500 artwork via TonAPI.' }),
        el('div', { className: 'field' }, [el('label', { text: 'Collection contract' }), collSel]),
        el('label', { className: 'offer-card-top' }, [
          importChk,
          el('span', { className: 'list-sub', text: 'Import new on-chain NFTs into My Gifts' }),
        ]),
        el('button', {
          type: 'button',
          className: 'buy-btn',
          text: 'Sync from TON',
          onClick: async () => {
            clear(resultHost);
            resultHost.appendChild(el('div', { className: 'list-sub', text: 'Syncing via TonAPI...' }));
            try {
              const res = await api('/api/parser/sync-collection', {
                method: 'POST',
                body: JSON.stringify({ collection_slug: collSel.value, limit: 6, import_new: importChk.checked }),
              });
              clear(resultHost);
              resultHost.appendChild(
                el('div', { className: 'fair-box', text: `Synced ${res.collections.length} collection(s), updated ${res.artwork_updated}, imported ${res.imported}` }),
              );
              await refreshActiveTab();
            } catch (err) {
              clear(resultHost);
              resultHost.appendChild(el('div', { className: 'notice-box', text: err.message }));
            }
          },
        }),
        resultHost,
      );
    } else {
      const addrIn = el('input', { className: 'input', placeholder: 'EQ... or UQ... wallet address' });
      bodyNodes.push(
        el('div', { className: 'list-sub', text: 'Scan any TON wallet and list owned Telegram Gift NFTs.' }),
        el('div', { className: 'btn-row' }, [
          addrIn,
          el('button', {
            type: 'button',
            className: 'buy-btn',
            text: 'Scan',
            onClick: async () => {
              clear(resultHost);
              resultHost.appendChild(el('div', { className: 'list-sub', text: 'Scanning wallet...' }));
              try {
                const res = await api(`/api/parser/wallet-nfts?address=${encodeURIComponent(addrIn.value.trim())}`);
                clear(resultHost);
                if (!res.items.length) {
                  resultHost.appendChild(el('div', { className: 'empty', text: 'No NFTs found on this wallet.' }));
                  return;
                }
                res.items.slice(0, 12).forEach((it) => {
                  resultHost.appendChild(
                    el('div', { className: 'list-item' }, [
                      el('div', { className: 'mini-thumb bd-default' }, [
                        createGiftMedia(it.image_url, 'gem', it.name),
                      ]),
                      el('div', { className: 'list-main' }, [
                        el('div', { className: 'list-title', text: it.name }),
                        el('div', { className: 'wallet-nft-meta', text: it.collection_name }),
                      ]),
                      it.tonviewer_url
                        ? el('a', { className: 'ext-link', href: it.tonviewer_url, target: '_blank', rel: 'noopener noreferrer', 'aria-label': 'Open on Tonviewer' }, [ico('external', 'ui-ico-sm')])
                        : null,
                    ]),
                  );
                });
              } catch (err) {
                clear(resultHost);
                resultHost.appendChild(el('div', { className: 'notice-box', text: err.message }));
              }
            },
          }),
        ]),
        resultHost,
      );
    }

    openDialog('action-dialog', t('parser_title'), bodyNodes);
  }

  function openWithdrawDialog() {
    const addrIn = el('input', { className: 'input', placeholder: 'EQ... / UQ... address' });
    const amtIn = el('input', { className: 'input', value: '1.00', placeholder: 'Amount' });
    openDialog('action-dialog', t('withdraw'), [
      el('div', { className: 'list-sub' }, ['Available ', tonNode(state.me ? state.me.balance_nano : 0), ', min ', tonNode(state.config.min_withdraw_ton_nano)]),
      el('div', { className: 'field' }, [el('label', { text: 'Destination TON address' }), addrIn]),
      el('div', { className: 'field' }, [el('label', { text: 'Amount (TON)' }), amtIn]),
      el('button', {
        type: 'button',
        className: 'buy-btn primary-light',
        text: 'Submit withdrawal',
        onClick: async () => {
          const nano = tonToNano(amtIn.value);
          if (!nano) return showToast('Invalid amount');
          try {
            await api('/api/wallet/withdraw', { method: 'POST', body: JSON.stringify({ to_address: addrIn.value, amount_nano: nano }) });
            closeDialog('action-dialog');
            showToast('Withdrawal queued');
            await refreshActiveTab();
          } catch (err) { showToast(err.message); }
        },
      }),
    ]);
  }

  function openListGiftDialog(gift) {
    const kindSel = el('select', { className: 'select' }, [
      el('option', { value: 'fixed', text: 'Fixed price' }),
      el('option', { value: 'auction', text: 'Timed auction' }),
    ]);
    const priceIn = el('input', { className: 'input', value: '15.00' });
    const durIn = el('input', { className: 'input', type: 'number', value: '24', min: '1', max: '168' });
    openDialog('action-dialog', `List ${gift.collection_name} #${gift.gift_number}`, [
      el('div', { className: 'field' }, [el('label', { text: 'Listing mode' }), kindSel]),
      el('div', { className: 'field' }, [el('label', { text: 'Price or starting bid (TON)' }), priceIn]),
      el('div', { className: 'field' }, [el('label', { text: 'Auction duration (hours, 1-168)' }), durIn]),
      el('button', {
        type: 'button',
        className: 'buy-btn',
        text: 'Publish listing',
        onClick: async () => {
          const nano = tonToNano(priceIn.value);
          if (!nano) return showToast('Enter valid price');
          try {
            await api('/api/listings', {
              method: 'POST',
              body: JSON.stringify({ gift_id: gift.id, kind: kindSel.value, price_nano: nano, duration_hours: Number(durIn.value) || 24 }),
            });
            closeDialog('action-dialog');
            showToast('Listed on Market');
            await refreshActiveTab();
          } catch (err) { showToast(err.message); }
        },
      }),
    ]);
  }

  function openCreateGiveawayDialog(gift) {
    const titleIn = el('input', { className: 'input', placeholder: 'Giveaway title' });
    const chanIn = el('input', { className: 'input', placeholder: '@channel (optional)' });
    const volIn = el('input', { className: 'input', value: '0', placeholder: 'Min volume TON' });
    const maxIn = el('input', { className: 'input', type: 'number', value: '500', min: '0', max: '100000' });
    const durIn = el('input', { className: 'input', type: 'number', value: '24', min: '1', max: '336' });
    openDialog('action-dialog', `Giveaway ${gift.collection_name} #${gift.gift_number}`, [
      el('div', { className: 'list-sub', text: 'SHA-256 commit-reveal: seed stays hidden until the draw finishes.' }),
      el('div', { className: 'field' }, [el('label', { text: 'Title' }), titleIn]),
      el('div', { className: 'field' }, [el('label', { text: 'Channel (@username)' }), chanIn]),
      el('div', { className: 'field-row-2' }, [
        el('div', { className: 'field' }, [el('label', { text: 'Min vol (TON)' }), volIn]),
        el('div', { className: 'field' }, [el('label', { text: 'Max users' }), maxIn]),
      ]),
      el('div', { className: 'field' }, [el('label', { text: 'Duration (hours)' }), durIn]),
      el('button', {
        type: 'button',
        className: 'buy-btn primary-light',
        text: 'Create giveaway',
        onClick: async () => {
          const minVolNano = volIn.value.trim() ? tonToNano(volIn.value) : 0;
          if (minVolNano === null) return showToast('Invalid min volume');
          try {
            await api('/api/giveaways', {
              method: 'POST',
              body: JSON.stringify({
                gift_id: gift.id,
                title: titleIn.value.trim() || `${gift.collection_name} Drop`,
                channel_username: chanIn.value.trim(),
                duration_hours: Number(durIn.value) || 24,
                min_volume_nano: minVolNano,
                max_participants: Number(maxIn.value) || 0,
              }),
            });
            closeDialog('action-dialog');
            showToast('Giveaway created');
            state.tab = 'giveaways';
            await refreshActiveTab();
          } catch (err) { showToast(err.message); }
        },
      }),
    ]);
  }

  // ---- Views ----

  function renderMarket(root) {
    root.appendChild(
      el('div', { className: 'mode-tabs' }, [
        el('button', {
          type: 'button',
          className: state.mode === 'fixed' ? 'active' : '',
          text: t('buy_now'),
          onClick: () => { state.mode = 'fixed'; void refreshActiveTab(); },
        }),
        el('button', {
          type: 'button',
          className: state.mode === 'auction' ? 'active' : '',
          text: t('auctions'),
          onClick: () => { state.mode = 'auction'; void refreshActiveTab(); },
        }),
      ]),
    );

    const strip = el('div', { className: 'collections-strip' }, [
      el('button', {
        type: 'button',
        className: state.collection === 'all' ? 'coll-pill no-thumb active' : 'coll-pill no-thumb',
        onClick: () => { state.collection = 'all'; void refreshActiveTab(); },
      }, [
        el('div', { className: 'coll-pill-text' }, [
          el('div', { className: 'coll-pill-name', text: t('all_gifts') }),
          el('div', { className: 'coll-pill-floor', text: `${state.collections.reduce((a, c) => a + Number(c.listed_count || 0), 0)} ${t('listed')}` }),
        ]),
      ]),
      ...state.collections.map((c) =>
        el('button', {
          type: 'button',
          className: state.collection === c.slug ? 'coll-pill active' : 'coll-pill',
          onClick: () => { state.collection = c.slug; void refreshActiveTab(); },
        }, [
          el('div', { className: 'coll-thumb' }, [createGiftMedia(c.preview_image_url, c.icon_key, c.name)]),
          el('div', { className: 'coll-pill-text' }, [
            el('div', { className: 'coll-pill-name', text: c.name }),
            el('div', { className: 'coll-pill-floor' }, [c.floor_nano > 0 ? tonNode(c.floor_nano) : 'No floor']),
          ]),
        ]),
      ),
    ]);
    root.appendChild(strip);

    if (state.collection !== 'all') {
      const coll = state.collections.find((c) => c.slug === state.collection);
      if (coll) {
        root.appendChild(
          el('div', { className: 'coll-banner' }, [
            el('div', { className: 'coll-banner-top' }, [
              el('span', { className: 'coll-banner-title', text: coll.name }),
              el('div', { className: 'quick-chips' }, [
                coll.contract_address
                  ? el('a', { className: 'ext-link', href: `https://tonviewer.com/${encodeURIComponent(coll.contract_address)}`, target: '_blank', rel: 'noopener noreferrer' }, ['Tonviewer', ico('external', 'ui-ico-sm')])
                  : null,
                state.me && state.me.is_admin
                  ? el('button', {
                      type: 'button',
                      className: 'buy-btn secondary sm',
                      text: t('sync_ton'),
                      onClick: async () => {
                        try {
                          showToast(`Syncing ${coll.name}`);
                          const res = await api('/api/parser/sync-collection', {
                            method: 'POST',
                            body: JSON.stringify({ collection_slug: coll.slug, limit: 6, import_new: false }),
                          });
                          showToast(`Updated ${res.artwork_updated} items`);
                          await refreshActiveTab();
                        } catch (err) { showToast(err.message); }
                      },
                    })
                  : null,
              ]),
            ]),
            el('div', { className: 'coll-stats-grid' }, [
              el('div', { className: 'cstat' }, [el('div', { className: 'cstat-lbl', text: 'Floor' }), el('div', { className: 'cstat-val' }, [tonNode(coll.floor_nano)])]),
              el('div', { className: 'cstat' }, [el('div', { className: 'cstat-lbl', text: '24h vol' }), el('div', { className: 'cstat-val' }, [tonNode(coll.volume_24h_nano)])]),
              el('div', { className: 'cstat' }, [el('div', { className: 'cstat-lbl', text: 'Supply' }), el('div', { className: 'cstat-val', text: String(coll.supply || 0) })]),
            ]),
          ]),
        );
      }
    }

    const searchIn = el('input', {
      type: 'search',
      className: 'input',
      placeholder: t('search_ph'),
      value: state.search,
      onInput: (e) => {
        state.search = e.target.value;
        clearTimeout(window.__mrktSearchT);
        window.__mrktSearchT = setTimeout(() => void refreshActiveTab(), 220);
      },
    });
    const bdSel = el('select', {
      className: 'select',
      onChange: (e) => { state.backdrop = e.target.value; void refreshActiveTab(); },
    }, [
      el('option', { value: 'all', text: t('backdrop') }),
      ...['Onyx Black', 'Cyberpunk', 'Midnight Blue', 'Emerald', 'Crimson', 'Gold Dust', 'Lavender', 'Sapphire'].map((b) =>
        el('option', { value: b, text: b, selected: state.backdrop === b }),
      ),
    ]);
    const sortSel = el('select', {
      className: 'select',
      onChange: (e) => { state.sort = e.target.value; void refreshActiveTab(); },
    }, [
      el('option', { value: 'rarity', text: 'Rarest', selected: state.sort === 'rarity' }),
      el('option', { value: 'price_asc', text: 'Low price', selected: state.sort === 'price_asc' }),
      el('option', { value: 'price_desc', text: 'High price', selected: state.sort === 'price_desc' }),
      el('option', { value: 'newest', text: 'Newest', selected: state.sort === 'newest' }),
    ]);
    root.appendChild(el('div', { className: 'filter-row' }, [searchIn, bdSel, sortSel]));

    if (state.marketItems.length === 0) {
      root.appendChild(el('div', { className: 'empty', text: t('empty_gifts') }));
      return;
    }

    const grid = el('div', { className: 'gift-grid' });
    for (const item of state.marketItems) {
      const inCart = state.cart.has(item.listing_id);
      const isAuc = item.kind === 'auction';
      const displayPrice = isAuc && item.highest_bid_nano > 0 ? item.highest_bid_nano : item.price_nano;
      const usdStr = fmtUsd(displayPrice);
      grid.appendChild(
        el('article', { className: 'gift-card' }, [
          el('div', {
            className: `gift-art ${backdropClass(item.backdrop)}`,
            onClick: () => void openGiftDetail(item.gift_id),
          }, [
            el('div', { className: 'art-badge-top', text: `#${item.gift_number}` }),
            !isAuc
              ? el('button', {
                  type: 'button',
                  className: inCart ? 'art-cart-toggle in-cart' : 'art-cart-toggle',
                  'aria-label': inCart ? 'Remove from cart' : 'Add to cart',
                  onClick: (e) => {
                    e.stopPropagation();
                    if (state.cart.has(item.listing_id)) state.cart.delete(item.listing_id);
                    else state.cart.add(item.listing_id);
                    updateChrome();
                    render();
                  },
                }, [ico(inCart ? 'check' : 'plus', 'ui-ico-sm')])
              : el('div', { className: 'art-auc-timer' }, [ico('clock', 'ui-ico-sm'), fmtCountdown(item.ends_at)]),
            createGiftMedia(item.image_url, item.icon_key, `${item.collection_name} #${item.gift_number}`),
          ]),
          el('div', { className: 'gift-meta' }, [
            el('div', { className: 'gift-title', text: item.collection_name }),
            el('div', { className: 'gift-sub' }, [
              el('span', { text: item.model }),
              el('span', { text: fmtRarity(item.model_rarity_bps) }),
            ]),
            el('button', {
              type: 'button',
              className: isAuc ? 'buy-btn auc' : 'buy-btn',
              onClick: () => {
                if (isAuc) { void openGiftDetail(item.gift_id); return; }
                void api('/api/buy', { method: 'POST', body: JSON.stringify({ listing_id: item.listing_id }) })
                  .then(() => {
                    state.cart.delete(item.listing_id);
                    showToast(`Bought ${item.collection_name} #${item.gift_number}`);
                    return refreshActiveTab();
                  })
                  .catch((err) => showToast(err.message));
              },
            }, [isAuc ? tonNode(displayPrice, 'Bid') : tonNode(displayPrice, '', 'TON')]),
            usdStr ? el('div', { className: 'price-usd-row' }, [el('span', { text: item.backdrop }), el('span', { text: usdStr })]) : null,
          ]),
        ]),
      );
    }
    root.appendChild(grid);
  }

  function renderOffers(root) {
    const inc = state.offers.incoming || [];
    const out = state.offers.outgoing || [];

    root.appendChild(
      el('section', { className: 'panel' }, [
        el('div', { className: 'panel-head' }, [
          el('h2', { className: 'panel-title', text: `${t('incoming')} (${inc.length})` }),
          el('span', { className: 'badge green', text: 'Escrow' }),
        ]),
        ...(inc.length === 0
          ? [el('div', { className: 'list-sub', text: 'No incoming offers.' })]
          : inc.map((o) =>
              el('div', { className: 'list-item offer-card' }, [
                el('div', { className: 'offer-card-top' }, [
                  el('div', { className: `mini-thumb ${backdropClass(o.backdrop)}` }, [
                    createGiftMedia(o.image_url, o.icon_key, o.collection_name),
                  ]),
                  el('div', { className: 'list-main' }, [
                    el('div', { className: 'list-title', text: `${o.collection_name} #${o.gift_number}` }),
                    el('div', { className: 'list-sub' }, [
                      tonNode(o.amount_nano, '', 'TON'),
                      ` from ${o.buyer_username ? '@' + o.buyer_username : o.buyer_name}`,
                    ]),
                  ]),
                ]),
                el('div', { className: 'btn-row' }, [
                  el('button', {
                    type: 'button',
                    className: 'buy-btn success sm',
                    text: t('accept'),
                    onClick: () =>
                      void api(`/api/offers/${o.id}/accept`, { method: 'POST' })
                        .then(() => { showToast('Offer accepted'); return refreshActiveTab(); })
                        .catch((err) => showToast(err.message)),
                  }),
                  el('button', {
                    type: 'button',
                    className: 'buy-btn danger sm',
                    text: t('decline'),
                    onClick: () =>
                      void api(`/api/offers/${o.id}/close`, { method: 'POST' })
                        .then(() => { showToast('Offer declined'); return refreshActiveTab(); })
                        .catch((err) => showToast(err.message)),
                  }),
                ]),
              ]),
            )),
      ]),
    );

    root.appendChild(
      el('section', { className: 'panel' }, [
        el('div', { className: 'panel-head' }, [
          el('h2', { className: 'panel-title', text: `${t('outgoing')} (${out.length})` }),
        ]),
        ...(out.length === 0
          ? [el('div', { className: 'list-sub', text: 'Open any gift on Market to send an offer.' })]
          : out.map((o) =>
              el('div', { className: 'list-item' }, [
                el('div', { className: `mini-thumb ${backdropClass(o.backdrop)}` }, [
                  createGiftMedia(o.image_url, o.icon_key, o.collection_name),
                ]),
                el('div', { className: 'list-main' }, [
                  el('div', { className: 'list-title', text: `${o.collection_name} #${o.gift_number}` }),
                  el('div', { className: 'list-sub' }, [tonNode(o.amount_nano, '', `TON, ${o.status}`)]),
                ]),
                o.status === 'open'
                  ? el('button', {
                      type: 'button',
                      className: 'buy-btn secondary sm',
                      text: t('cancel'),
                      onClick: () =>
                        void api(`/api/offers/${o.id}/close`, { method: 'POST' })
                          .then(() => { showToast('Offer cancelled'); return refreshActiveTab(); })
                          .catch((err) => showToast(err.message)),
                    })
                  : el('span', { className: 'badge', text: o.status }),
              ]),
            )),
      ]),
    );
  }

  function renderGiveaways(root) {
    if (state.giveaways.length === 0) {
      root.appendChild(el('div', { className: 'empty', text: 'No active giveaways.' }));
      return;
    }
    for (const gw of state.giveaways) {
      const isMine = state.me && gw.creator_tg_id === state.me.tg_id;
      const capLabel = gw.max_participants > 0 ? `${gw.entries_count}/${gw.max_participants}` : `${gw.entries_count}`;
      root.appendChild(
        el('div', { className: 'panel' }, [
          el('div', { className: 'list-item gw-row' }, [
            el('div', { className: `mini-thumb thumb-lg ${backdropClass(gw.backdrop)}` }, [
              createGiftMedia(gw.image_url, gw.icon_key, gw.collection_name),
            ]),
            el('div', { className: 'list-main' }, [
              el('div', { className: 'list-title', text: gw.title }),
              el('div', { className: 'list-sub', text: `${gw.collection_name} #${gw.gift_number}, ${gw.channel_username || 'Public'}` }),
              el('div', { className: 'gw-badges' }, [
                el('span', { className: 'badge blue', text: `${capLabel} joined` }),
                el('span', { className: gw.status === 'active' ? 'badge amber' : 'badge green' }, [
                  gw.status === 'active' ? ico('clock', 'ui-ico-sm') : null,
                  gw.status === 'active' ? fmtCountdown(gw.ends_at) : gw.status,
                ]),
                gw.min_volume_nano > 0 ? el('span', { className: 'badge' }, ['Min ', tonNode(gw.min_volume_nano)]) : null,
                gw.draw_seed_hash ? el('span', { className: 'badge green' }, [ico('shield', 'ui-ico-sm'), t('fair_badge')]) : null,
              ]),
            ]),
          ]),
          gw.draw_seed_hash
            ? el('div', {
                className: 'fair-box',
                text: gw.status === 'drawn' && gw.draw_seed
                  ? `sha256: ${gw.draw_seed_hash.slice(0, 18)}... | seed: ${gw.draw_seed.slice(0, 18)}...`
                  : `commit sha256: ${gw.draw_seed_hash.slice(0, 28)}...`,
              })
            : null,
          gw.status === 'active'
            ? el('div', { className: 'btn-row' }, [
                el('button', {
                  type: 'button',
                  className: gw.joined ? 'buy-btn secondary' : 'buy-btn primary-light',
                  text: gw.joined ? t('joined') : t('participate'),
                  disabled: gw.joined,
                  onClick: () =>
                    void api(`/api/giveaways/${gw.id}/join`, { method: 'POST' })
                      .then(() => { showToast('Joined giveaway'); return refreshActiveTab(); })
                      .catch((err) => showToast(err.message)),
                }),
                isMine
                  ? el('button', {
                      type: 'button',
                      className: 'buy-btn auc',
                      text: t('draw_winner'),
                      onClick: () =>
                        void api(`/api/giveaways/${gw.id}/draw`, { method: 'POST' })
                          .then((res) => { showToast(`Winner: ${res.winner_tg_id}`); return refreshActiveTab(); })
                          .catch((err) => showToast(err.message)),
                    })
                  : el('button', {
                      type: 'button',
                      className: 'buy-btn secondary',
                      text: t('view_gift'),
                      onClick: () => void openGiftDetail(gw.gift_id),
                    }),
              ])
            : el('div', { className: 'list-sub', text: gw.winner_tg_id ? `Winner: ${gw.winner_username ? '@' + gw.winner_username : gw.winner_name}` : 'Cancelled' }),
        ]),
      );
    }
  }

  function renderActivity(root) {
    const labelMap = {
      sold: ['Sold', 'green'],
      offer_accepted: ['Offer', 'green'],
      auction_settled: ['Won', 'green'],
      listed: ['Listed', 'blue'],
      auction_started: ['Auction', 'amber'],
      bid: ['Bid', 'amber'],
      offer_created: ['Offer', 'blue'],
      delisted: ['Delist', 'red'],
      giveaway_created: ['Giveaway', 'blue'],
      giveaway_won: ['Prize', 'green'],
      ton_deposit: ['TON in', 'green'],
      cryptobot_deposit: ['CB in', 'green'],
      stars_deposit: ['Stars in', 'green'],
      ton_withdraw: ['Withdraw', 'amber'],
      gift_imported: ['Imported', 'blue'],
    };

    root.appendChild(
      el('div', { className: 'collections-strip' }, [
        ...['all', 'sold', 'listed', 'bid', 'offer_created', 'gift_imported'].map((ev) =>
          el('button', {
            type: 'button',
            className: state.activityFilter === ev ? 'coll-pill no-thumb pill-compact active' : 'coll-pill no-thumb pill-compact',
            text: ev === 'all' ? 'All' : ev === 'offer_created' ? 'Offers' : ev === 'gift_imported' ? 'Imported' : ev[0].toUpperCase() + ev.slice(1),
            onClick: () => { state.activityFilter = ev; void refreshActiveTab(); },
          }),
        ),
      ]),
    );

    const panel = el('div', { className: 'panel' });
    if (state.activity.length === 0) {
      panel.appendChild(el('div', { className: 'list-sub', text: 'No events yet.' }));
    } else {
      for (const a of state.activity) {
        const [badgeText, badgeCls] = labelMap[a.event_type] || [a.event_type, ''];
        const title = a.collection_name
          ? `${a.collection_name} #${(a.meta && a.meta.gift_number) || ''}`
          : a.event_type.replace('_', ' ');
        panel.appendChild(
          el('div', { className: 'list-item' }, [
            el('div', { className: 'list-main' }, [
              el('div', { className: 'list-title', text: title }),
              el('div', {
                className: 'list-sub',
                text: `${a.actor_username ? '@' + a.actor_username : a.actor_name || 'system'}, ${new Date(a.created_at * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}`,
              }),
            ]),
            el('div', { className: 'act-right' }, [
              el('span', { className: `badge ${badgeCls}`, text: badgeText }),
              a.amount_nano > 0 ? el('span', { className: 'act-amount' }, [tonNode(a.amount_nano)]) : null,
            ]),
          ]),
        );
      }
    }
    root.appendChild(panel);
  }

  function renderProfile(root) {
    if (!state.me) {
      root.appendChild(el('div', { className: 'empty', text: 'Loading wallet...' }));
      return;
    }
    const me = state.me;

    root.appendChild(
      el('section', { className: 'wallet-card' }, [
        el('div', { className: 'panel-head' }, [
          el('span', { className: 'wallet-handle', text: me.username ? `@${me.username}` : me.first_name }),
          el('span', { className: state.config.ton_configured ? 'badge green' : 'badge', text: state.config.ton_configured ? 'TON live' : 'Wallet' }),
        ]),
        el('div', { className: 'wallet-amount' }, [ico('ton', 'ui-ico-ton'), fmtTon(me.balance_nano)]),
        fmtUsd(me.balance_nano) ? el('div', { className: 'wallet-usd', text: fmtUsd(me.balance_nano) }) : null,
        el('div', { className: 'wallet-stats' }, [
          el('div', { className: 'wstat' }, [el('div', { className: 'wstat-label', text: t('escrow') }), el('div', { className: 'wstat-val', text: fmtTon(me.frozen_nano) })]),
          el('div', { className: 'wstat' }, [el('div', { className: 'wstat-label', text: t('trades') }), el('div', { className: 'wstat-val', text: String(me.trades_count) })]),
          el('div', { className: 'wstat' }, [el('div', { className: 'wstat-label', text: t('ref_earned') }), el('div', { className: 'wstat-val', text: fmtTon(me.ref_earned_nano) })]),
        ]),
        el('div', { className: 'btn-row' }, [
          el('button', { type: 'button', className: 'buy-btn primary-light', text: t('deposit'), onClick: () => void openDepositDialog('ton') }),
          el('button', { type: 'button', className: 'buy-btn secondary', text: t('withdraw'), onClick: openWithdrawDialog }),
        ]),
      ]),
    );

    root.appendChild(
      el('section', { className: 'panel' }, [
        el('div', { className: 'panel-head' }, [
          el('h2', { className: 'panel-title', text: t('ref_title') }),
          el('span', { className: 'badge', text: `${me.referrals_count || 0} refs` }),
        ]),
        el('div', { className: 'mono-box', text: me.ref_link }),
        el('div', { className: 'btn-row' }, [
          el('button', {
            type: 'button',
            className: 'buy-btn secondary sm',
            onClick: async () => {
              try { await navigator.clipboard.writeText(me.ref_link); showToast('Link copied'); }
              catch (_) { showToast('Copy failed'); }
            },
          }, [ico('copy', 'ui-ico-sm'), t('copy_ref')]),
          el('button', {
            type: 'button',
            className: 'buy-btn secondary sm',
            onClick: () => openParserDialog('tme'),
          }, [ico('scan', 'ui-ico-sm'), t('parser_title')]),
        ]),
      ]),
    );

    const gifts = me.gifts || [];
    root.appendChild(
      el('section', { className: 'panel' }, [
        el('div', { className: 'panel-head' }, [
          el('h2', { className: 'panel-title', text: `${t('my_gifts')} (${gifts.length})` }),
        ]),
        ...(gifts.length === 0
          ? [el('div', { className: 'list-sub', text: 'Buy or import a gift to see it here.' })]
          : gifts.map((g) =>
              el('div', { className: 'list-item gift-col-item' }, [
                el('div', { className: 'gift-col-head', onClick: () => void openGiftDetail(g.id) }, [
                  el('div', { className: `mini-thumb ${backdropClass(g.backdrop)}` }, [
                    createGiftMedia(g.image_url, g.icon_key, g.collection_name),
                  ]),
                  el('div', { className: 'list-main' }, [
                    el('div', { className: 'list-title', text: `${g.collection_name} #${g.gift_number}` }),
                    el('div', { className: 'list-sub', text: `${g.model}, ${g.backdrop}` }),
                  ]),
                  el('span', { className: g.status === 'owned' ? 'badge green' : 'badge amber', text: g.status }),
                ]),
                g.status === 'owned'
                  ? el('div', { className: 'btn-row-3' }, [
                      el('button', { type: 'button', className: 'buy-btn sm', text: 'List', onClick: () => openListGiftDialog(g) }),
                      el('button', { type: 'button', className: 'buy-btn secondary sm', text: 'Giveaway', onClick: () => openCreateGiveawayDialog(g) }),
                      el('button', {
                        type: 'button',
                        className: 'buy-btn secondary sm',
                        text: 'Withdraw',
                        onClick: () =>
                          void api(`/api/gifts/${g.id}/withdraw`, { method: 'POST' })
                            .then(() => { showToast('Queued for withdrawal'); return refreshActiveTab(); })
                            .catch((err) => showToast(err.message)),
                      }),
                    ])
                  : g.active_listing_id
                    ? el('button', {
                        type: 'button',
                        className: 'buy-btn danger sm',
                        onClick: () =>
                          void api(`/api/listings/${g.active_listing_id}`, { method: 'DELETE' })
                            .then(() => { showToast('Listing cancelled'); return refreshActiveTab(); })
                            .catch((err) => showToast(err.message)),
                      }, [tonNode(g.active_listing_price_nano, 'Cancel listing')])
                    : null,
              ]),
            )),
      ]),
    );
  }

  function render() {
    const root = document.getElementById('view-root');
    clear(root);
    if (state.tab === 'market') renderMarket(root);
    else if (state.tab === 'offers') renderOffers(root);
    else if (state.tab === 'giveaways') renderGiveaways(root);
    else if (state.tab === 'activity') renderActivity(root);
    else renderProfile(root);
    updateChrome();
  }

  function init() {
    for (const tabName of ['market', 'offers', 'giveaways', 'activity', 'profile']) {
      const slot = document.getElementById(`ico-${tabName}`);
      if (slot) slot.appendChild(window.MRKTArtwork.createNavIcon(tabName));
    }
    const iconSlots = [
      ['ico-parser', 'scan', 'ui-ico'],
      ['ico-cart', 'cart', 'ui-ico'],
      ['ico-header-ton', 'ton', 'ui-ico-ton'],
      ['ico-header-plus', 'plus', 'ui-ico-sm'],
    ];
    for (const [id, name, cls] of iconSlots) {
      const node = document.getElementById(id);
      if (node) node.appendChild(ico(name, cls));
    }
    document.querySelectorAll('.icon-close[data-close-dialog]').forEach((btn) => {
      btn.appendChild(ico('close', 'ui-ico'));
      btn.addEventListener('click', () => closeDialog(btn.dataset.closeDialog));
    });
    document.querySelectorAll('.tab-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.tab = btn.dataset.tab;
        void refreshActiveTab();
      });
    });
    document.getElementById('balance-btn').addEventListener('click', () => void openDepositDialog('ton'));
    document.getElementById('parser-btn').addEventListener('click', () => openParserDialog('tme'));
    document.getElementById('lang-btn').addEventListener('click', () => {
      state.lang = state.lang === 'en' ? 'ru' : 'en';
      localStorage.setItem('mrkt_lang', state.lang);
      render();
    });
    document.getElementById('cart-btn').addEventListener('click', openCartSweepDialog);
    void refreshActiveTab();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
