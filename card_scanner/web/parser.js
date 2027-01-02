/* 名片文字解析:把 OCR 出來的純文字拆成姓名、公司、職稱、電話、Email、地址等欄位。
 * 純函式、不碰 DOM,瀏覽器與 Node(測試)共用。 */
(function (root) {
  'use strict';

  const FIELDS = ['name', 'nameEn', 'company', 'department', 'title', 'mobile', 'tel', 'ext', 'fax',
    'email', 'website', 'address', 'taxId', 'lineId'];

  // 全形英數與符號轉半形,統一各種破折號、冒號
  function toHalfWidth(s) {
    return String(s || '')
      .replace(/[！-～]/g, c => String.fromCharCode(c.charCodeAt(0) - 0xFEE0))
      .replace(/　/g, ' ')
      .replace(/[‐‑‒–—―﹣－]/g, '-')
      .replace(/[：﹕]/g, ':');
  }

  const CJK = '\\u3400-\\u9fff\\uf900-\\ufaff';
  const reCJK = new RegExp('[' + CJK + ']');
  const reCJKOnly = new RegExp('^[' + CJK + '·・]+$');

  const COMPANY_RE = /(股份有限公司|有限公司|公司|企業社|集團|事務所|工作室|研究院|研究所|基金會|協會|銀行|醫院|大學|工業|實業|科技|貿易|商行|株式会社|株式會社|\b(inc|corp|corporation|co|company|ltd|limited|llc|gmbh|plc|pte|s\.a|ag|group|technologies|technology|industries)\b\.?)/i;
  const TITLE_WORDS = ['董事長', '副董事長', '總裁', '執行長', '總經理', '副總經理', '副總', '協理', '經理', '副理', '襄理', '處長', '副處長',
    '廠長', '課長', '科長', '組長', '主任', '主管', '專員', '工程師', '研究員', '技術員', '業務代表', '業務', '總監', '特助', '秘書', '顧問',
    '會計師', '律師', '醫師', '教授', '助理', '店長', '負責人', '創辦人', '合夥人', '部長', '董事', '監事', '代表', '設計師', '採購'];
  const TITLE_RE = new RegExp('(' + TITLE_WORDS.join('|') + ')|\\b(ceo|cto|cfo|coo|cio|vp|svp|evp|president|vice president|director|manager|engineer|' +
    'sales|specialist|consultant|assistant|founder|co-founder|partner|owner|officer|representative|executive|supervisor|lead|head of|analyst|designer|buyer)\\b', 'i');
  const DEPT_RE = /([^\s]{1,12}(部|處|課|室|組|中心|事業群|事業部|實驗室)(?!長))|\b(dept\.?|department|division|r&d|sales dept)\b/i;
  const ADDR_RE = /(縣|市|區|鄉|鎮|路|街|大道|巷|弄|段|號|樓|省)/;
  const ADDR_EN_RE = /\b(rd|road|st|street|ave|avenue|blvd|boulevard|lane|ln|alley|sec\.?|section|no\.|floor|fl\.?|suite|ste|bldg|building|dist\.?|district|city|county|taiwan|r\.o\.c|china|japan|usa)\b/i;
  const EMAIL_RE = /[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}/;
  const URL_RE = /((https?:\/\/)?(www\.)?[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.(com|net|org|tw|cn|jp|kr|io|co|biz|info|edu|gov|hk|sg|de|uk|us|fr|it|es|nl|ch|at|se|eu|ca|au|in|my|vn|th|ph|id|ai|app|dev|design|tech|cloud|shop|store|online|studio|asia|me|tv|cc)(\.[a-z]{2})?(?![a-z0-9])(\/[^\s]*)?|(https?:\/\/|www\.)[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+(\/[^\s]*)?)/i;
  const PHONE_RE = /(\+?\(?\d[\d\s\-().\/]{5,}\d)(\s*(#|ext\.?|轉|分機|x)\s*\d{1,6})?/i;

  // 長標籤冒號可省略;單一字母標籤(T、F、M、A…)必須接冒號,避免把「ACME」的 A 當成地址標籤
  // 英文標籤必須是完整的字:「Director」不是「direct」、「Officer」不是「office」
  const label = (long, short) => new RegExp('^(?:(?:' + long + ')(?![a-z])\\s*[:.]?' + (short ? '|(?:' + short + ')\\s*[:.]' : '') + ')\\s*', 'i');
  // 電話類標籤:名片上標示為手機 / 電話 / 傳真的內容一定是號碼(見 parseCardText)
  const MOBILE_L = '手\\s*機\\s*(?:號碼)?|行動\\s*電話|行\\s*動|携帯|휴대폰|핸드폰|mobile\\s*phone|mobile|mob|cell\\s*phone|cellphone|cell|📱|\\(m\\)';
  const FAX_L = '傳\\s*真|传真|fax|facsimile|팩스|📠|\\(f\\)';
  const TEL_L = '電\\s*話|电话|市話|公司電話|辦公室|總機|專線|直撥|直線|代表號|tel|telephone|phone|office|direct|전화|☎|📞|✆|℡|\\([toh]\\)';
  const LABELS = {
    mobile: label(MOBILE_L, 'm'),
    fax: label(FAX_L, 'f'),
    tel: label(TEL_L, 't|o|p|h'),
    name: label('姓\\s*名|name'),
    email: label('e-?mail|電子郵件|信箱|郵件', 'e'),
    website: label('網址|網站|website|web|url', 'w'),
    address: label('地\\s*址|(?:公司|工廠|總公司|分公司|通訊|聯絡|營業)地址|[廠厂]\\s*址|住址|總公司(?=\\s*[:])|工廠(?=\\s*[:])|address|addr|add', 'a'),
    taxId: label('統一編號|統編|tax\\s*id|vat'),
    lineId: label('line\\s*id|line'),
  };

  function cleanPhone(s) {
    return s.replace(/[^\d+#()\- ]/g, '').replace(/\s+/g, ' ').replace(/\s*-\s*/g, '-').trim();
  }
  function phoneDigits(s) { return String(s || '').replace(/\D/g, ''); }
  // 分機的各種寫法:#215、分機215、分機:215、轉 215、轉分機 215、(分機 215)、內線 215、ext. 215、x215
  const EXT_WORD = '(?:#|轉?\\s*分\\s*機|转?\\s*分\\s*机|轉|转|內線|内线|extension|extn?\\.?|x)';
  const EXT_IN = new RegExp('\\s*[,(]?\\s*' + EXT_WORD + '\\s*[:.#]?\\s*(\\d{1,6})\\s*\\)?(?!\\d)', 'gi');
  const EXT_ALONE = new RegExp('^\\(?\\s*(?:#|轉?\\s*分\\s*機|转?\\s*分\\s*机|轉|內線|内线|extension|extn?)\\s*[:.#]*\\s*(\\d{1,6})\\s*\\)?$', 'i');
  /** 電話裡的分機拆成獨立欄位。只有一支電話帶分機時才拆(該電話排第一);多支各有分機則留在號碼後面,以免對不上 */
  function splitExt(fields) {
    if (!fields.tel) return fields;
    const parts = String(fields.tel).split(/\s*\/\s*/).filter(Boolean).map(p => { const m = p.match(/^(.*?\d.*?)\s*#\s*(\d{1,6})$/); return m ? { n: m[1].trim(), e: m[2] } : { n: p, e: '' }; });
    const withExt = parts.filter(p => p.e);
    if (fields.ext || withExt.length !== 1) return fields;
    return { ...fields, tel: [withExt[0], ...parts.filter(p => !p.e)].map(p => p.n).join(' / '), ext: withExt[0].e };
  }
  /** splitExt 的反向:分機寫回第一支電話後面 */
  function joinExt(fields) {
    if (!fields.ext) return fields;
    const { ext, ...rest } = fields, [first, ...more] = String(fields.tel || '').split(/\s*\/\s*/).filter(Boolean);
    return first ? { ...rest, tel: [first + ' #' + ext, ...more].join(' / ') } : fields;
  }

  /** 從一段文字取出所有電話號碼(「0912-345-678 / 0988-111-222」、「02-1234-5678 轉 12」) */
  function phoneNumbers(text) {
    text = String(text).replace(EXT_IN, ' #$1 ');
    const out = [];
    for (const part of String(text).split(/\s*(?:[\/、,;]|\s{2,}|或)\s*/)) {
      const ph = part.match(PHONE_RE);
      if (!ph) continue;
      const d = phoneDigits(ph[1]);
      if (d.length < 6 || d.length > 15) continue;
      out.push(cleanPhone(ph[1]) + (ph[2] ? ' #' + phoneDigits(ph[2]) : ''));
    }
    // 「(02)」這種區碼被切開時,整段再試一次
    if (!out.length) { const ph = String(text).match(PHONE_RE); if (ph && phoneDigits(ph[1]).length >= 6 && phoneDigits(ph[1]).length <= 15) out.push(cleanPhone(ph[1]) + (ph[2] ? ' #' + phoneDigits(ph[2]) : '')); }
    return out;
  }
  function isMobile(p) {
    const d = phoneDigits(p);
    const intl = /^\s*(\+|00)/.test(p);
    return (!intl && (/^09\d{8}$/.test(d) || /^1[3-9]\d{9}$/.test(d))) || /^(00)?8869\d{8}$/.test(d) || /^(00)?861[3-9]\d{9}$/.test(d);
  }
  function addTo(fields, key, value) {
    value = String(value || '').trim();
    if (!value) return;
    const parts = fields[key] ? fields[key].split(' / ') : [];
    if (!parts.includes(value)) parts.push(value);
    fields[key] = parts.join(' / ');
  }

  // 一行裡可能同時有「T: 02-1234 F: 02-5678」:依標籤切段
  function splitLabeled(line) {
    const re = new RegExp('(?:(?:' + [MOBILE_L, FAX_L, TEL_L, '統一編號|統編|e-?mail'].join('|') + ')\\s*[:.]?(?=\\s*[+(\\d])|(?:\\b[tfmoh]\\b|e-?mail)\\s*[:.])', 'gi');
    const idx = [];
    let m;
    while ((m = re.exec(line))) idx.push(m.index);
    if (idx.length < 2) return [line];
    if (idx[0] > 0) idx.unshift(0);
    return idx.map((s, i) => line.slice(s, idx[i + 1]).trim()).filter(Boolean);
  }

  // 名片上的姓名幾乎都沒有「姓名:」標籤,直接列出(通常字最大)。以常見姓氏、字數、不在常見非姓名詞表中來判斷
  const COMPOUND_SURNAMES = ['歐陽', '司馬', '諸葛', '上官', '張簡', '范姜', '東方', '皇甫', '司徒', '公孫', '令狐', '慕容', '尉遲', '長孫', '夏侯', '端木', '徐辜', '張廖', '簡廖', '周黃', '劉張', '江謝', '陳李', '黃陳'];
  const SURNAMES = new Set(('陳林黃張李王吳劉蔡楊許鄭謝洪郭邱曾廖賴徐周葉蘇莊呂江何蕭羅高潘簡朱鍾游彭詹胡施沈余盧梁趙顏柯翁魏孫戴范方宋鄧杜傅侯曹薛丁卓阮馬董温溫唐藍石蔣古紀姚連馮歐程湯黎田康姜白汪鄒尤巫鐘涂龔嚴韓袁金童陸夏柳凃邵錢伍倪溫于譚駱熊任甘秦顧毛章史官萬俞雷粘饒張闕凌崔尹孔辛武辜陶段龍韋葛池孟褚殷麥賀賈莫文管關向包丘梅華利裴樊房全佘左花齊鄞卜伊竇巴喬冉祝鄔車談舒宮滕牛聶尚畢耿岳'
    + '陈刘杨许郑谢郭邱曾赖叶苏庄吕罗萧钟胡沈卢梁赵颜魏孙戴邓杜曹薛董温蓝蒋纪连冯欧汤汪邹巫涂龚严韩袁陆钱伦谭骆顾万俞饶阙尹辜陶龙韦叶贺贾关裴乔聂毕').split(''));
  // 名片上常見、長度像姓名卻不是姓名的詞
  const NOT_NAMES = new Set(['敬上', '謹上', '敬啟', '台灣', '臺灣', '中國', '日本', '總公司', '分公司', '營業處', '服務處', '辦事處', '工廠', '門市', '總部', '本部', '歡迎', '聯絡', '聯絡人', '簡介', '地圖', '營業時間',
    '服務項目', '產品', '服務', '專業', '品質', '誠信', '創新', '官網', '官方網站', '粉絲團', '掃描', '加入', '好友', '新竹', '台北', '臺北', '台中', '臺中', '台南', '臺南', '高雄', '桃園', '竹北', '總代理', '經銷', '代理', '客服', '專線']);
  function surnameOf(name) {
    const c = COMPOUND_SURNAMES.find(x => name.startsWith(x) && name.length >= 3);
    return c || (SURNAMES.has(name[0]) ? name[0] : '');
  }
  /** 姓名候選的分數(0 = 不是姓名):有常見姓氏、3 字最常見 */
  function nameScore(compact) {
    if (!looksLikeName(compact) || NOT_NAMES.has(compact)) return 0;
    let sc = 1;
    if (surnameOf(compact)) sc += 3;
    if (compact.length === 3) sc += 1.5; else if (compact.length === 2) sc += 0.5; else if (compact.length === 4 && COMPOUND_SURNAMES.some(x => compact.startsWith(x))) sc += 1.5;
    return sc;
  }

  function looksLikeName(line) {
    const compact = line.replace(/\s+/g, '');
    if (reCJKOnly.test(compact) && compact.length >= 2 && compact.length <= 4) return !COMPANY_RE.test(compact) && !TITLE_RE.test(compact) && !ADDR_RE.test(compact) && !DEPT_RE.test(compact);
    return false;
  }
  function looksLikeEnglishName(line) {
    const t = line.trim();
    if (!/^[A-Za-z][A-Za-z.'\- ,]{2,40}$/.test(t)) return false;
    if (COMPANY_RE.test(t) || TITLE_RE.test(t) || ADDR_EN_RE.test(t)) return false;
    const words = t.replace(/,/g, ' ').split(/\s+/).filter(Boolean);
    return words.length >= 2 && words.length <= 4 && words.every(w => /^[A-Z]/.test(w) || /^[a-z]{1,3}$/.test(w));
  }

  /* ---------- OCR 常見誤認的修正 ---------- */
  // 行尾 1–2 個英文字母的雜訊(大字姓名旁常被多辨識出「Mg」「jg」)
  function cleanNoise(l) {
    return l.replace(new RegExp('([' + CJK + '])\\s+[A-Za-z]{1,2}$'), '$1').replace(/^[A-Za-z]{1,2}\s+(?=[\u3400-\u9fff])/, '').trim();
  }
  // 號碼中的英文字母誤認:O→0、I/l/|→1、S→5、B→8(前後是數字時)
  function fixDigits(s) {
    if ((s.match(/\d/g) || []).length < 5) return s;
    return s.replace(/(?<=[\d\s\-().])[Oo](?=[\d\s\-().])|(?<=[\d\-])[Oo]|[Oo](?=\d)/g, '0')
      .replace(/(?<=\d)[Il|!](?=\d)|(?<=[\d\-])[Il|](?=[\d\-])/g, '1')
      .replace(/(?<=\d)S(?=\d)/g, '5').replace(/(?<=\d)B(?=\d)/g, '8');
  }
  // 已知是電話欄(有標籤):整段只有數字與長得像數字的字母時,全部換成數字
  const LOOKALIKE = { O: '0', o: '0', D: '0', Q: '0', I: '1', l: '1', '|': '1', '!': '1', i: '1', Z: '2', z: '2', S: '5', s: '5', B: '8', G: '6', b: '6', g: '9', q: '9' };
  function digitsOnly(s) {
    const t = String(s).trim();
    const core = t.replace(new RegExp('\\s*[,(]?\\s*' + EXT_WORD + '\\s*[:.#]?\\s*[\\dOoIl|]{1,6}\\s*\\)?$', 'i'), '');
    if (/^[\d\s\-+().\/OoDQIl|!iZzSsBGbgq]+$/.test(core) && /\d/.test(core)) {
      return core.replace(/[OoDQIl|!iZzSsBGbgq]/g, c => LOOKALIKE[c]) + t.slice(core.length).replace(/[OoIl|]/g, c => LOOKALIKE[c]);
    }
    return fixDigits(t);
  }
  function fixEmail(s) {
    return s.replace(/^(e-?mail|信箱|電子郵件)[\s:.]*(?=[\w.+-]+\s*@)/i, '').replace(/[©®]|\(at\)|\[at\]/gi, '@').replace(/\s*@\s*/g, '@').replace(/\s*\.\s*(?=[a-z]{2,}\b)/gi, '.')
      .replace(/\.(conm|corn|c0m|cotn|comn|cam|con)(?=\.|\b|$)/gi, '.com').replace(/\.c0(?=\.)/gi, '.co');
  }
  // 「@」常被誤認成「e@」:若去掉 e 後正好是英文姓名的結尾,就去掉
  function fixEmailName(email, nameEn) {
    const m = email.match(/^(.+)e@(.+)$/);
    if (!m || !nameEn) return email;
    const last = nameEn.toLowerCase().split(/\s+/).filter(Boolean).pop() || '';
    return last && m[1].endsWith(last) ? m[1] + '@' + m[2] : email;
  }
  function fixCompany(s) {
    return s.replace(/股份有.公司/, '股份有限公司').replace(/股.有限公司/, '股份有限公司').replace(/(?<!股份)有[^限]公司$/, '有限公司');
  }
  const TITLE_TAIL = ['專員', '經理', '副理', '協理', '襄理', '處長', '課長', '組長', '主任', '總監', '董事', '顧問', '秘書', '助理', '廠長', '部長', '科長', '技師', '店長'];
  function fixTitle(s) {
    const t = s.replace(/\s+$/, '');
    const tail = t.slice(-2);
    if (!/^[\u3400-\u9fff]{2}$/.test(tail) || TITLE_TAIL.includes(tail) || TITLE_RE.test(tail) || TITLE_WORDS.some(w => t.endsWith(w))) return s;
    const cand = TITLE_TAIL.filter(w => w[1] === tail[1] || w[0] === tail[0]);
    return cand.length === 1 ? t.slice(0, -2) + cand[0] : s;
  }

  // 「T 03-578…」「E mail@…」「W www…」:單一字母標籤省略冒號,後面的內容符合該類型時補上;「公司 02-…」是電話
  function normalizeLabels(l) {
    return l.replace(/(^|\s)([TMFH](?=\d)|[TMFOHD]\s+)(?=[+(]?\d[\d\-() ]{6})/g, (m, a, b) => a + b.trim() + ': ')
      .replace(/^公\s*司\s*:?\s*(?=[+(]?\d)/, '電話: ')
      .replace(/^E\s+(?=\S+@)/, 'E: ').replace(/^W(?:[\s:.]+(?=w{3}\.|https?:)|(?=w{3}\.))/i, 'W: ').replace(/^A\s+(?=[\u3400-\u9fff]{2,})/, 'A: ');
  }
  // 以縣市開頭且帶門牌的一定是地址(「…工業區一路」不是公司)
  const isAddress = l => /^(〒?\s*[\d\-]{3,8})?\s*((台灣|臺灣)省?)?\s*[\u3400-\u9fff]{2,3}[市縣][\u3400-\u9fff]/.test(l) && /\d/.test(l) && (l.match(new RegExp(ADDR_RE.source, 'g')) || []).length >= 3
    || /^(〒?\s*[\d\-]{3,8})?\s*(東京都|北海道|(大阪|京都)府|[\u3400-\u9fff]{2,3}県)/.test(l);
  const COMPANY_END = /(公司|事務所|企業社|商行|工作室|株式会社|銀行|醫院|大學|研究院|研究所)$/;

  /** 解析名片文字。input 是純文字,或 [{text, h}](h = 字高,用來找姓名:名片上姓名通常字最大)。回傳 {fields, unmatched}:fields 是各欄位字串,unmatched 是沒歸類的行。 */
  function parseCardText(input) {
    const rows = Array.isArray(input) ? input : null, text = rows ? rows.map(r => r.text).join('\n') : input;
    const compactKey = s => toHalfWidth(s).replace(/[\s|¦]+/g, '');
    // 這一段文字印得多大(相對於整張名片的中位數)
    const hs = rows ? rows.map(r => r.h).filter(Boolean).sort((a, b) => a - b) : [], medH = hs[hs.length >> 1] || 0;
    const sizeOf = seg => {
      if (!medH) return 1;
      const k = compactKey(seg), r = rows.filter(x => compactKey(x.text).includes(k)).sort((a, b) => b.h - a.h)[0];
      return r ? r.h / medH : 1;
    };
    const sizeBonus = seg => Math.max(0, Math.min(3, (sizeOf(seg) - 1.15) * 3));
    const fields = {};
    const unmatched = [];
    // OCR 常在中文字之間插入空白(「股 份 有 限 公 司」):整行多半是單字時才去掉中文字之間的空白,
    // 「王大明 業務經理」這種刻意分隔的不動
    const spacedOut = l => {
      const toks = l.split(' ').filter(t => reCJK.test(t));
      return toks.length >= 2 && toks.filter(t => t.length === 1).length / toks.length >= 0.7;
    };
    // 只把連續的單一中文字接起來:「陳 小 華 資深工程師」→「陳小華 資深工程師」
    const joinSingles = l => l.split(' ').reduce((acc, tok) => {
      const prev = acc[acc.length - 1];
      if (prev && prev.single && tok.length === 1 && reCJK.test(tok)) { prev.t += tok; return acc; }
      acc.push({ t: tok, single: tok.length === 1 && reCJK.test(tok) });
      return acc;
    }, []).map(x => x.t).join(' ');
    // 左右分欄的名片:OCR 保留的大段空白(3 格以上)視為欄位分隔,拆成獨立的行
    const lines = toHalfWidth(text).split(/\r?\n|[ \t]{3,}/)
      .map(l => l.replace(/[|¦]/g, ' ').replace(/\s+/g, ' ').trim())
      .map(l => (spacedOut(l) ? joinSingles(l) : l))
      .map(normalizeLabels)
      .map(cleanNoise)
      // 「Ivy Liu 業務專員」:英文姓名與中文職稱拆開
      .flatMap(l => { const m = l.match(/^([A-Za-z][A-Za-z.'\-]*(?: [A-Za-z][A-Za-z.'\-]*){0,3})\s+([\u3400-\u9fff].*)$/); return m && looksLikeEnglishName(m[1]) && TITLE_RE.test(m[2]) ? [m[1], m[2]] : [l]; })
      .filter(l => (l.length > 1 || /^(號|樓|室)$/.test(l)) && !/^[^\w\u3400-\u9fff]+$/.test(l));
    const pending = []; // 先處理有明確格式的,剩下的再判斷姓名/公司/職稱
    let pendingPhone = null; // 只有電話標籤、號碼在下一行時記住標籤

    for (const raw of lines) {
      for (let seg of splitLabeled(raw)) {
        let handled = false;
        // Email(OCR 常在 @ 兩側多出空白)
        const emailSeg = fixEmail(seg);
        const em = emailSeg.match(EMAIL_RE);
        if (em) { addTo(fields, 'email', em[0].toLowerCase()); seg = emailSeg.replace(em[0], '').replace(LABELS.email, '').trim(); handled = !seg || seg.length < 3; if (handled) continue; }

        if (LABELS.taxId.test(seg)) { const d = seg.match(/\d{8}/); if (d) { fields.taxId = d[0]; continue; } }
        if (LABELS.lineId.test(seg)) { addTo(fields, 'lineId', seg.replace(LABELS.lineId, '')); continue; }

        const alone = seg.match(EXT_ALONE);
        if (alone) { if (!fields.ext) fields.ext = alone[1]; continue; } // 分機自己一行或一欄

        let label = null;
        for (const k of ['mobile', 'fax', 'tel']) if (LABELS[k].test(seg)) { label = k; break; }
        // 標籤單獨一行、號碼在下一行:沿用上一行的標籤
        if (!label && pendingPhone && /\d/.test(seg) && !reCJK.test(seg.replace(/(轉|分機)/g, ''))) label = pendingPhone;
        pendingPhone = null;
        if (label) {
          // 有電話類標籤的內容一定是電話:取出號碼,不會被當成其他欄位
          const body = digitsOnly(seg.replace(LABELS[label], ''));
          const nums = phoneNumbers(body);
          if (nums.length) nums.forEach(n => addTo(fields, label, n));
          else if (phoneDigits(body).length >= 4) addTo(fields, label, cleanPhone(body)); // OCR 糊掉也留在電話欄,待人工核對
          else if (!phoneDigits(body)) pendingPhone = label;
          continue;
        }
        const body = fixDigits(seg);
        const ph = body.match(PHONE_RE);
        const digits = ph ? phoneDigits(ph[1]) : '';
        if (ph && digits.length >= 7 && digits.length <= 15 && ph[0].length >= body.replace(/\s/g, '').length * 0.6) {
          for (const num of phoneNumbers(body)) addTo(fields, isMobile(num) ? 'mobile' : 'tel', num);
          continue;
        }

        if (LABELS.website.test(seg) || (!reCJK.test(seg) && URL_RE.test(seg) && !/\s/.test(seg.replace(LABELS.website, '').trim()))) {
          const u = seg.replace(LABELS.website, '').match(URL_RE);
          if (u) { addTo(fields, 'website', u[0].replace(/[),;]+$/, '')); continue; }
        }

        if (isAddress(seg.replace(LABELS.address, ''))) { addTo(fields, 'address', seg.replace(LABELS.address, '')); continue; }
        if (LABELS.address.test(seg)) { addTo(fields, 'address', seg.replace(LABELS.address, '')); continue; }
        const hasDigit = /\d/.test(seg);
        if (hasDigit && reCJK.test(seg) && (seg.match(new RegExp(ADDR_RE.source, 'g')) || []).length >= 2 && !COMPANY_RE.test(seg.replace(/\d.*$/, ''))) { addTo(fields, 'address', seg); continue; }
        const enHits = hasDigit && !reCJK.test(seg) ? (seg.match(new RegExp(ADDR_EN_RE.source, 'gi')) || []).length : 0;
        if (enHits >= 2 || (enHits === 1 && /^\s*(no\.?\s*)?\d/i.test(seg))) { addTo(fields, 'address', seg); continue; }
        pending.push(seg);
      }
    }

    // 先在所有剩下的行裡找出最像姓名的一行:單獨的姓名、「姓名 職稱」、「姓名 English Name」、或有「姓名:」標籤的行
    const nameRe = new RegExp('^([' + CJK + '·・]{2,5})\\s+(.+)$');
    let bestName = null;
    pending.forEach((seg, i) => {
      let cand = null, extra = null, sc = 0;
      if (LABELS.name.test(seg)) { cand = seg.replace(LABELS.name, '').replace(/\s+/g, ''); sc = 100; }
      else {
        const compact = seg.replace(/\s+/g, '');
        sc = nameScore(compact);
        if (sc) { cand = compact; sc += sizeBonus(seg); }
        // 「總經理 黃俊傑」:職稱在前
        const tm = seg.match(new RegExp('^(.{2,16})\\s+([' + CJK + '·・]{2,5}|(?:[' + CJK + '] ){1,3}[' + CJK + '])$'));
        if (tm && TITLE_RE.test(tm[1]) && !COMPANY_RE.test(tm[1])) {
          const nm = tm[2].replace(/\s+/g, ''), ns = nameScore(nm);
          if (ns > 2) { cand = nm; extra = { title: tm[1].trim() }; sc = ns + 0.5 + sizeBonus(seg); }
        }
        const m = seg.match(nameRe);
        if (m) {
          const head = m[1].replace(/\s+/g, ''), rest = m[2].trim(), hs = nameScore(head);
          const restIsTitle = TITLE_RE.test(rest) && rest.length <= 30, restIsEn = /^[A-Za-z][A-Za-z.'\- ]{2,40}$/.test(rest) && !COMPANY_RE.test(rest);
          const hb = hs + 0.5 + sizeBonus(seg);
          if (hs && (restIsTitle || restIsEn) && hb > sc) { cand = head; extra = restIsTitle ? { title: rest } : { nameEn: rest }; sc = hb; }
        }
      }
      if (cand && (!bestName || sc > bestName.sc)) bestName = { i, name: cand, extra, sc };
    });

    for (const [i, seg] of pending.entries()) {
      const compact = seg.replace(/\s+/g, '');
      if (bestName && i === bestName.i) {
        fields.name = bestName.name;
        if (bestName.extra && bestName.extra.title) {
          const tt = bestName.extra.title, dm = tt.match(DEPT_RE);
          if (dm && !fields.department && dm[0].length < tt.length) { fields.department = dm[0].trim(); addTo(fields, 'title', tt.replace(dm[0], '').trim()); } else addTo(fields, 'title', tt);
        }
        if (bestName.extra && bestName.extra.nameEn) fields.nameEn = bestName.extra.nameEn;
        continue;
      }
      // 地址被拆成兩行(「…三路 9」+「號」或「…路」+「18 號 3 樓」)
      if (/^[\d\s\-之]*(號|樓|室|F)/.test(compact) && compact.length <= 10 && /[\u3400-\u9fff]/.test(compact)) {
        const last = fields.address ? fields.address.split(' / ').pop() : '';
        if (last && !/(號|樓|室)$/.test(last.replace(/\s+/g, ''))) { fields.address = fields.address + (/\d$/.test(last) ? ' ' : '') + seg; continue; }
      }
      if (!fields.address && /^[\u3400-\u9fff]{2,4}(市|縣)/.test(compact) && (compact.match(new RegExp(ADDR_RE.source, 'g')) || []).length >= 3 && !COMPANY_RE.test(compact)) {
        fields.address = seg; continue;
      }
      if (COMPANY_RE.test(seg) && (COMPANY_END.test(compact) || !(TITLE_RE.test(seg) && seg.length <= 8))) {
        // 公司名常帶英文名,中文優先
        if (!fields.company || (!reCJK.test(fields.company) && reCJK.test(seg))) fields.company = fields.company && !reCJK.test(seg) ? fields.company : seg;
        else if (!fields.companyEn && !reCJK.test(seg)) fields.companyEn = seg;
        else unmatched.push(seg);
        continue;
      }
      if (/^[^\s]{1,12}(部|處|課|室|組|中心|事業群|事業部|實驗室)$/.test(compact) && !fields.department) { fields.department = compact; continue; }
      if (TITLE_RE.test(seg) && seg.length <= 40) {
        const dm = seg.match(DEPT_RE);
        if (dm && !fields.department && dm[0].length < seg.length) {
          fields.department = dm[0].trim();
          const rest = seg.replace(dm[0], '').trim();
          if (rest) addTo(fields, 'title', rest);
        } else addTo(fields, 'title', seg);
        continue;
      }
      if (DEPT_RE.test(seg) && seg.length <= 24 && !fields.department) { fields.department = seg; continue; }
      if (!fields.nameEn && looksLikeEnglishName(seg)) { fields.nameEn = seg; continue; }
      unmatched.push(seg);
    }

    if (fields.name) fields.name = fields.name.replace(/^(范?)薑/, '$1姜'); // 「薑」不是姓氏
    if (fields.company) fields.company = fixCompany(fields.company);
    if (fields.title) fields.title = fixTitle(fields.title);
    if (fields.email) fields.email = fields.email.split(' / ').map(e => fixEmailName(e, fields.nameEn || (/^[a-z ]+$/i.test(fields.name || '') ? fields.name : ''))).join(' / ');
    // 沒抓到中文姓名時,用英文名
    if (!fields.name && fields.nameEn) { fields.name = fields.nameEn; delete fields.nameEn; }
    if (!fields.company && fields.companyEn) { fields.company = fields.companyEn; delete fields.companyEn; }
    // 沒公司名但有 Email 網域:用網域當線索
    if (!fields.company && fields.email && !/(gmail|yahoo|hotmail|outlook|icloud|msn|qq|163|126|hinet)\./i.test(fields.email)) {
      fields.companyHint = fields.email.split('@')[1].split('.')[0];
    }
    return { fields: splitExt(fields), unmatched };
  }

  /** 每個欄位值出現在哪幾行:{欄位: [行號]},供「在照片上標出來」與可信度提示使用 */
  function locate(fields, texts) {
    const key = s => toHalfWidth(s).toLowerCase().replace(/[\s\-()#.,:|/]/g, ''), T = texts.map(key), out = {};
    for (const [k, v] of Object.entries(fields)) {
      if (k === 'ext') continue; // 位置跟著電話(見下)
      const hit = new Set();
      for (const part of String(v).split(' / ')) {
        const p = key(part); if (!p) continue;
        let i = T.findIndex(t => t === p); if (i < 0) i = T.findIndex(t => t.includes(p));
        if (i >= 0) hit.add(i); else T.forEach((t, j) => { if (t.length > 3 && p.includes(t)) hit.add(j); });
      }
      if (hit.size) out[k] = [...hit];
    }
    if (fields.ext) { // 短數字到處都可能出現:先找電話那一行,再找寫著「分機」的行
      const has = i => new RegExp('(^|\\D)' + fields.ext + '(\\D|$)').test(toHalfWidth(texts[i]).replace(/\s+/g, ' ')), all = texts.map((_, i) => i);
      const i = [...(out.tel || []), ...all.filter(i => new RegExp(EXT_WORD, 'i').test(toHalfWidth(texts[i])))].find(has);
      if (i !== undefined) out.ext = [i];
    }
    return out;
  }

  const api = { parseCardText, splitExt, joinExt, locate, toHalfWidth, phoneDigits, isMobile, FIELDS };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.CardParser = api;
})(typeof self !== 'undefined' ? self : this);
