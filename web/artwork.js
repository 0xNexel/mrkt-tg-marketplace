/* Pure createElementNS SVG icon and fallback artwork generator — zero innerHTML, zero emoji. */
(function () {
  const SVG_NS = 'http://www.w3.org/2000/svg';

  function svgEl(tag, attrs, children) {
    const node = document.createElementNS(SVG_NS, tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v !== undefined && v !== null) node.setAttribute(k, String(v));
      }
    }
    if (children) {
      for (const ch of children) {
        if (ch) node.appendChild(ch);
      }
    }
    return node;
  }

  function createGiftIcon(iconKey) {
    switch (iconKey) {
      case 'pepe':
        return svgEl('svg', { viewBox: '0 0 80 80' }, [
          svgEl('ellipse', { cx: 40, cy: 48, rx: 24, ry: 20, fill: '#22C55E' }),
          svgEl('circle', { cx: 28, cy: 29, r: 10, fill: '#4ADE80' }),
          svgEl('circle', { cx: 52, cy: 29, r: 10, fill: '#4ADE80' }),
          svgEl('circle', { cx: 28, cy: 29, r: 5.5, fill: '#FFFFFF' }),
          svgEl('circle', { cx: 52, cy: 29, r: 5.5, fill: '#FFFFFF' }),
          svgEl('circle', { cx: 29.5, cy: 29.5, r: 2.8, fill: '#0F172A' }),
          svgEl('circle', { cx: 50.5, cy: 29.5, r: 2.8, fill: '#0F172A' }),
          svgEl('path', { d: 'M24 52 Q40 62 56 52', stroke: '#14532D', 'stroke-width': 4, fill: 'none', 'stroke-linecap': 'round' }),
          svgEl('path', { d: 'M27 17 L40 9 L53 17 L49 23 L31 23 Z', fill: '#FACC15', stroke: '#A16207', 'stroke-width': 1.5 }),
        ]);
      case 'cap':
        return svgEl('svg', { viewBox: '0 0 80 80' }, [
          svgEl('path', { d: 'M14 48 C14 25, 66 25, 66 48 Z', fill: '#0EA5E9' }),
          svgEl('path', { d: 'M18 47 H66 C71 47, 74 52, 68 55 H26 C18 55, 13 51, 18 47 Z', fill: '#0284C7' }),
          svgEl('circle', { cx: 40, cy: 25, r: 4, fill: '#E0F2FE' }),
          svgEl('path', { d: 'M32 39 L40 31 L48 39 L40 43 Z', fill: '#E0F2FE' }),
        ]);
      case 'peach':
        return svgEl('svg', { viewBox: '0 0 80 80' }, [
          svgEl('circle', { cx: 33, cy: 46, r: 19, fill: '#FB7185' }),
          svgEl('circle', { cx: 47, cy: 46, r: 19, fill: '#FDBA74' }),
          svgEl('circle', { cx: 40, cy: 47, r: 17, fill: '#F43F5E', 'fill-opacity': 0.35 }),
          svgEl('path', { d: 'M40 28 C41 18, 45 14, 52 14', stroke: '#78350F', 'stroke-width': 3.5, fill: 'none', 'stroke-linecap': 'round' }),
          svgEl('ellipse', { cx: 52, cy: 23, rx: 10, ry: 5.5, fill: '#34D399', transform: 'rotate(-20 52 23)' }),
        ]);
      case 'shard':
        return svgEl('svg', { viewBox: '0 0 80 80' }, [
          svgEl('polygon', { points: '40,8 62,36 40,72 18,36', fill: '#38BDF8' }),
          svgEl('polygon', { points: '40,8 62,36 40,42', fill: '#BAE6FD' }),
          svgEl('polygon', { points: '40,42 18,36 40,72', fill: '#0284C7' }),
          svgEl('polygon', { points: '40,8 40,42 18,36', fill: '#7DD3FC' }),
        ]);
      case 'bag':
        return svgEl('svg', { viewBox: '0 0 80 80' }, [
          svgEl('path', { d: 'M24 27 C24 14, 56 14, 56 27', stroke: '#FBBF24', 'stroke-width': 5, fill: 'none' }),
          svgEl('rect', { x: 16, y: 27, width: 48, height: 40, rx: 12, fill: '#D97706' }),
          svgEl('rect', { x: 16, y: 27, width: 48, height: 14, rx: 7, fill: '#F59E0B' }),
          svgEl('circle', { cx: 40, cy: 49, r: 9, fill: '#FEF3C7' }),
        ]);
      case 'cigar':
        return svgEl('svg', { viewBox: '0 0 80 80' }, [
          svgEl('rect', { x: 14, y: 38, width: 52, height: 16, rx: 7, fill: '#92400E', transform: 'rotate(-24 40 46)' }),
          svgEl('rect', { x: 42, y: 31, width: 9, height: 16, fill: '#FACC15', transform: 'rotate(-24 46 39)' }),
          svgEl('circle', { cx: 18, cy: 55, r: 6, fill: '#FB923C' }),
        ]);
      case 'perfume':
        return svgEl('svg', { viewBox: '0 0 80 80' }, [
          svgEl('rect', { x: 32, y: 12, width: 16, height: 10, rx: 3, fill: '#FACC15' }),
          svgEl('rect', { x: 35, y: 22, width: 10, height: 8, fill: '#CBD5E1' }),
          svgEl('rect', { x: 18, y: 30, width: 44, height: 38, rx: 14, fill: '#A855F7' }),
          svgEl('rect', { x: 25, y: 40, width: 30, height: 18, rx: 6, fill: '#F5D0FE' }),
        ]);
      case 'rose':
        return svgEl('svg', { viewBox: '0 0 80 80' }, [
          svgEl('path', { d: 'M40 36 V70', stroke: '#10B981', 'stroke-width': 5, 'stroke-linecap': 'round' }),
          svgEl('circle', { cx: 40, cy: 27, r: 16, fill: '#E11D48' }),
          svgEl('circle', { cx: 40, cy: 27, r: 5, fill: '#881337' }),
        ]);
      case 'bear':
        return svgEl('svg', { viewBox: '0 0 80 80' }, [
          svgEl('circle', { cx: 24, cy: 24, r: 10, fill: '#D97706' }),
          svgEl('circle', { cx: 56, cy: 24, r: 10, fill: '#D97706' }),
          svgEl('circle', { cx: 40, cy: 40, r: 22, fill: '#F59E0B' }),
          svgEl('ellipse', { cx: 40, cy: 46, rx: 10, ry: 8, fill: '#FEF3C7' }),
          svgEl('circle', { cx: 32, cy: 36, r: 3, fill: '#1F2937' }),
          svgEl('circle', { cx: 48, cy: 36, r: 3, fill: '#1F2937' }),
          svgEl('circle', { cx: 40, cy: 43, r: 3, fill: '#78350F' }),
        ]);
      default:
        return svgEl('svg', { viewBox: '0 0 80 80' }, [
          svgEl('polygon', { points: '24,18 56,18 68,36 40,68 12,36', fill: '#0088CC' }),
          svgEl('polygon', { points: '24,18 56,18 48,36 32,36', fill: '#7DD3FC' }),
          svgEl('polygon', { points: '32,36 48,36 40,68', fill: '#38BDF8' }),
        ]);
    }
  }

  function createNavIcon(name) {
    const common = {
      viewBox: '0 0 24 24',
      fill: 'none',
      stroke: 'currentColor',
      'stroke-width': 1.8,
      'stroke-linecap': 'round',
      'stroke-linejoin': 'round',
    };
    switch (name) {
      case 'market':
        return svgEl('svg', common, [
          svgEl('rect', { x: 3, y: 3, width: 7.5, height: 7.5, rx: 2 }),
          svgEl('rect', { x: 13.5, y: 3, width: 7.5, height: 7.5, rx: 2 }),
          svgEl('rect', { x: 3, y: 13.5, width: 7.5, height: 7.5, rx: 2 }),
          svgEl('rect', { x: 13.5, y: 13.5, width: 7.5, height: 7.5, rx: 2 }),
        ]);
      case 'offers':
        return svgEl('svg', common, [
          svgEl('path', { d: 'M16 4l4 4-4 4' }),
          svgEl('path', { d: 'M4 8h16' }),
          svgEl('path', { d: 'M8 20l-4-4 4-4' }),
          svgEl('path', { d: 'M20 16H4' }),
        ]);
      case 'giveaways':
        return svgEl('svg', common, [
          svgEl('rect', { x: 3.5, y: 8.5, width: 17, height: 12, rx: 2 }),
          svgEl('path', { d: 'M12 8.5v12' }),
          svgEl('path', { d: 'M3.5 12.5h17' }),
          svgEl('path', { d: 'M12 8.5c-2.2 0-4.5-1.3-4.5-3.2 0-1.1.9-1.8 1.9-1.8 1.5 0 2.6 2 2.6 5z' }),
          svgEl('path', { d: 'M12 8.5c2.2 0 4.5-1.3 4.5-3.2 0-1.1-.9-1.8-1.9-1.8-1.5 0-2.6 2-2.6 5z' }),
        ]);
      case 'activity':
        return svgEl('svg', common, [
          svgEl('polyline', { points: '3 12 7.5 12 10 5 14 19 16.5 12 21 12' }),
        ]);
      default:
        return svgEl('svg', common, [
          svgEl('rect', { x: 3, y: 5, width: 18, height: 14, rx: 2.5 }),
          svgEl('path', { d: 'M3 10h18' }),
          svgEl('path', { d: 'M7 15h4' }),
        ]);
    }
  }

  function createUiIcon(name, className) {
    const cls = className || 'ui-ico';
    if (name === 'ton') {
      return svgEl('svg', { viewBox: '0 0 24 24', fill: 'none', class: cls, 'aria-hidden': 'true' }, [
        svgEl('path', {
          d: 'M18.9 5.5H5.1c-1.1 0-1.8 1.2-1.2 2.1l7.1 12.2c.4.7 1.5.7 1.9 0l7.1-12.2c.6-.9-.1-2.1-1.1-2.1zm-7.6 11.4L6.2 8.1c-.1-.2 0-.5.3-.5h4.8v9.3zm1.4 0V7.6h4.8c.3 0 .4.3.3.5l-5.1 8.8z',
          fill: 'currentColor',
        }),
      ]);
    }
    const common = {
      viewBox: '0 0 24 24',
      fill: 'none',
      stroke: 'currentColor',
      'stroke-width': 2,
      'stroke-linecap': 'round',
      'stroke-linejoin': 'round',
      class: cls,
      'aria-hidden': 'true',
    };
    switch (name) {
      case 'clock':
        return svgEl('svg', common, [
          svgEl('circle', { cx: 12, cy: 12, r: 9 }),
          svgEl('polyline', { points: '12 7 12 12 15.5 14' }),
        ]);
      case 'check':
        return svgEl('svg', common, [
          svgEl('polyline', { points: '5 12.5 10 17.5 19 7' }),
        ]);
      case 'plus':
        return svgEl('svg', common, [
          svgEl('path', { d: 'M12 5v14' }),
          svgEl('path', { d: 'M5 12h14' }),
        ]);
      case 'close':
        return svgEl('svg', common, [
          svgEl('path', { d: 'M6 6l12 12' }),
          svgEl('path', { d: 'M18 6L6 18' }),
        ]);
      case 'star':
        return svgEl('svg', common, [
          svgEl('polygon', { points: '12 3 14.8 8.7 21 9.6 16.5 14 17.6 20.2 12 17.2 6.4 20.2 7.5 14 3 9.6 9.2 8.7 12 3' }),
        ]);
      case 'external':
        return svgEl('svg', common, [
          svgEl('path', { d: 'M7 17L17 7' }),
          svgEl('path', { d: 'M9 7h8v8' }),
        ]);
      case 'scan':
        return svgEl('svg', common, [
          svgEl('path', { d: 'M4 8V6a2 2 0 0 1 2-2h2' }),
          svgEl('path', { d: 'M16 4h2a2 2 0 0 1 2 2v2' }),
          svgEl('path', { d: 'M20 16v2a2 2 0 0 1-2 2h-2' }),
          svgEl('path', { d: 'M8 20H6a2 2 0 0 1-2-2v-2' }),
          svgEl('path', { d: 'M7 12h10' }),
        ]);
      case 'cart':
        return svgEl('svg', common, [
          svgEl('path', { d: 'M6 8h12l-1 11H7L6 8z' }),
          svgEl('path', { d: 'M9 8V6a3 3 0 0 1 6 0v2' }),
        ]);
      case 'shield':
        return svgEl('svg', common, [
          svgEl('path', { d: 'M12 3l7 3v5c0 4.5-3 8.3-7 10-4-1.7-7-5.5-7-10V6l7-3z' }),
          svgEl('polyline', { points: '9 12 11 14 15.5 9.5' }),
        ]);
      case 'copy':
        return svgEl('svg', common, [
          svgEl('rect', { x: 9, y: 9, width: 11, height: 11, rx: 2 }),
          svgEl('path', { d: 'M5 15H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v1' }),
        ]);
      default:
        return svgEl('svg', common, [svgEl('circle', { cx: 12, cy: 12, r: 8 })]);
    }
  }

  window.MRKTArtwork = { createGiftIcon, createNavIcon, createUiIcon };
})();
