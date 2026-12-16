/* Minimal, safe Markdown renderer for assistant messages.
 * All input is HTML-escaped first; only http(s) links are produced. */
(function (global) {
  'use strict';

  function esc(s) {
    return String(s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function inline(src) {
    var codes = [];
    var s = src.replace(/(`+)([\s\S]*?[^`])\1(?!`)/g, function (_, ticks, code) {
      codes.push(code);
      return '\u0000' + (codes.length - 1) + '\u0000';
    });
    s = esc(s);
    s = s.replace(/\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g,
      '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
    s = s.replace(/\*\*([^*\n]+?)\*\*/g, '<strong>$1</strong>');
    s = s.replace(/__([^_\n]+?)__/g, '<strong>$1</strong>');
    s = s.replace(/(^|[^*\w])\*([^*\s][^*\n]*?)\*(?!\*)/g, '$1<em>$2</em>');
    s = s.replace(/~~([^~\n]+?)~~/g, '<del>$1</del>');
    s = s.replace(/\u0000(\d+)\u0000/g, function (_, n) {
      return '<code>' + esc(codes[+n]) + '</code>';
    });
    return s;
  }

  var FENCE = /^\s{0,3}(`{3,}|~{3,})\s*([\w+#.-]*)/;
  var HEADING = /^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/;
  var HR = /^\s{0,3}([-*_])(\s*\1){2,}\s*$/;
  var LIST = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;
  var QUOTE = /^\s{0,3}>\s?(.*)$/;
  var TABLE_SEP = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;

  function splitRow(line) {
    var s = line.trim();
    if (s.charAt(0) === '|') s = s.slice(1);
    if (s.charAt(s.length - 1) === '|' && s.charAt(s.length - 2) !== '\\') s = s.slice(0, -1);
    return s.split(/(?<!\\)\|/).map(function (c) { return c.trim().replace(/\\\|/g, '|'); });
  }

  function isBlockStart(line, next) {
    return FENCE.test(line) || HEADING.test(line) || HR.test(line) || LIST.test(line) ||
      QUOTE.test(line) || (line.indexOf('|') >= 0 && next !== undefined && TABLE_SEP.test(next));
  }

  function render(src) {
    var lines = String(src).replace(/\r\n?/g, '\n').split('\n');
    var out = [];
    var i = 0, m;
    while (i < lines.length) {
      var line = lines[i];
      if (!line.trim()) { i++; continue; }
      if ((m = line.match(FENCE))) {
        var fence = m[1], lang = m[2], buf = [];
        i++;
        while (i < lines.length && lines[i].trim().indexOf(fence) !== 0) { buf.push(lines[i]); i++; }
        i++;
        out.push('<pre class="code"' + (lang ? ' data-lang="' + esc(lang) + '"' : '') + '><code>' +
          esc(buf.join('\n')) + '</code></pre>');
        continue;
      }
      if ((m = line.match(HEADING))) {
        var level = m[1].length;
        out.push('<h' + level + '>' + inline(m[2]) + '</h' + level + '>');
        i++; continue;
      }
      if (HR.test(line)) { out.push('<hr>'); i++; continue; }
      if (line.indexOf('|') >= 0 && i + 1 < lines.length && TABLE_SEP.test(lines[i + 1])) {
        var head = splitRow(line);
        var aligns = splitRow(lines[i + 1]).map(function (c) {
          var l = c.charAt(0) === ':', r = c.charAt(c.length - 1) === ':';
          return l && r ? 'center' : r ? 'right' : l ? 'left' : '';
        });
        i += 2;
        var rows = [];
        while (i < lines.length && lines[i].trim() && lines[i].indexOf('|') >= 0) {
          rows.push(splitRow(lines[i])); i++;
        }
        var cell = function (tag, c, k) {
          var a = aligns[k] ? ' style="text-align:' + aligns[k] + '"' : '';
          return '<' + tag + a + '>' + inline(c || '') + '</' + tag + '>';
        };
        out.push('<div class="table-wrap"><table><thead><tr>' +
          head.map(function (c, k) { return cell('th', c, k); }).join('') + '</tr></thead><tbody>' +
          rows.map(function (r) {
            return '<tr>' + head.map(function (_, k) { return cell('td', r[k], k); }).join('') + '</tr>';
          }).join('') + '</tbody></table></div>');
        continue;
      }
      if (QUOTE.test(line)) {
        var q = [];
        while (i < lines.length && (m = lines[i].match(QUOTE))) { q.push(m[1]); i++; }
        out.push('<blockquote>' + render(q.join('\n')) + '</blockquote>');
        continue;
      }
      if (LIST.test(line)) {
        var items = [];
        while (i < lines.length) {
          m = lines[i].match(LIST);
          if (m) {
            items.push({ indent: m[1].replace(/\t/g, '    ').length, ordered: /\d/.test(m[2]),
              start: parseInt(m[2], 10), text: m[3] });
            i++;
          } else if (lines[i].trim() && /^\s+/.test(lines[i]) && items.length) {
            items[items.length - 1].text += '\n' + lines[i].trim();
            i++;
          } else {
            break;
          }
        }
        out.push(renderList(items));
        continue;
      }
      var para = [];
      while (i < lines.length && lines[i].trim() && !isBlockStart(lines[i], lines[i + 1])) {
        para.push(lines[i]); i++;
      }
      if (!para.length) { para.push(lines[i]); i++; }
      out.push('<p>' + para.map(inline).join('<br>') + '</p>');
    }
    return out.join('\n');
  }

  function renderList(items) {
    // Nest by indentation: deeper items become a sub-list of the previous item.
    var html = '';
    var stack = [];
    items.forEach(function (it) {
      while (stack.length && it.indent < stack[stack.length - 1].indent) {
        html += '</li></' + stack.pop().tag + '>';
      }
      var top = stack[stack.length - 1];
      if (!top || it.indent > top.indent) {
        var tag = it.ordered ? 'ol' : 'ul';
        var start = it.ordered && it.start > 1 ? ' start="' + it.start + '"' : '';
        html += '<' + tag + start + '>';
        stack.push({ indent: it.indent, tag: tag });
      } else {
        html += '</li>';
      }
      var text = it.text.split('\n').map(inline).join('<br>');
      text = text.replace(/^\[( |x|X)\]\s/, function (_, c) {
        return '<input type="checkbox" disabled' + (c === ' ' ? '' : ' checked') + '> ';
      });
      html += '<li>' + text;
    });
    while (stack.length) html += '</li></' + stack.pop().tag + '>';
    return html;
  }

  var api = { render: render, escape: esc };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else global.Markdown = api;
})(this);
