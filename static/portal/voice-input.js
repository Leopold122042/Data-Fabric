function dictationHint() {
  const platform = navigator.userAgentData?.platform || navigator.platform || '';
  if (/Android|iPhone|iPad/i.test(navigator.userAgent)
      || (/Mac/i.test(platform) && navigator.maxTouchPoints > 1)) {
    return '请点手机键盘上的麦克风开始听写。';
  }
  if (/Win/i.test(platform)) return '可按 Win + H 使用 Windows 语音输入。';
  if (/Mac/i.test(platform)) return '可按 Mac 的听写键，或从「编辑」菜单开始听写。';
  return '可在输入框中使用系统或输入法的语音输入。';
}

const errors = {
  'not-allowed': '无法使用浏览器麦克风，请查看此站点的麦克风权限。',
  'service-not-allowed': '浏览器暂不允许使用语音识别服务。',
  'audio-capture': '浏览器没有找到可用的麦克风。',
  'network': '浏览器的语音识别服务连接失败。',
  'language-not-supported': '当前浏览器无法识别普通话。',
  'no-speech': '没有听到清楚的语音，请再试一次。',
  'aborted': '语音输入已停止。'
};

const MAX_ALTERNATIVES = 3;
const START_TIMEOUT_MS = 20_000;
const FINISH_TIMEOUT_MS = 8_000;
const LOCAL_DICTATION = {langs: ['zh-CN'], processLocally: true, quality: 'dictation'};
const vocabulary = [
  '数据编织平台', 'OpenAlex', 'DOI', 'ORCID', 'HIS', 'LIS', 'PACS', 'EMR', 'Doris',
  '患者编号', '就诊科室', '医保类型', '出生日期', '现病史', '主诉', '生命体征',
  '体温', '血氧饱和度', '心率', '血红蛋白', '糖化血红蛋白', '参考区间', '检验结果',
  '影像检查', '慢病随访', '科研队列', '去重人数', '文献检索', '发表年份',
  '引用次数', '开放获取', '知识图谱', '逻辑表'
];

function setVocabularyHints(recognition) {
  const Phrase = window.SpeechRecognitionPhrase;
  if (typeof Phrase !== 'function' || !('phrases' in recognition)) return false;
  try {
    for (const term of vocabulary) recognition.phrases.push(new Phrase(term, 3));
    return true;
  } catch {
    // An exposed API may still reject hints for this recognition engine.
    try { recognition.phrases.splice(0); } catch {}
    return false;
  }
}

function vocabularyMatches(text) {
  const normalized = text.normalize('NFKC').toLowerCase();
  return vocabulary.filter(term => /^[a-z0-9]+$/i.test(term)
    ? new RegExp('\\b' + term.toLowerCase() + '\\b').test(normalized)
    : normalized.includes(term));
}

function alternativesFor(result, useVocabulary) {
  const choices = new Map();
  for (const alternative of Array.from(result).slice(0, MAX_ALTERNATIVES)) {
    const text = alternative.transcript || '';
    const key = text.trim();
    if (key && !choices.has(key)) choices.set(key, {text, confidence: alternative.confidence});
  }
  const ranked = [...choices.values()];
  const first = ranked[0];
  if (useVocabulary && ranked.length > 1 && first.confidence > 0 && !vocabularyMatches(first.text).length) {
    // Only prefer a real alternative when the recognizer scored it nearly as high.
    const index = ranked.findIndex(({text, confidence}, i) =>
      i > 0 && confidence > 0 && confidence >= first.confidence - 0.05 && vocabularyMatches(text).length);
    if (index > 0) ranked.unshift(...ranked.splice(index, 1));
  }
  return ranked.map(choice => choice.text);
}

function readResults(results, useVocabulary) {
  const segments = [];
  const interim = [];
  // Each event includes the existing final segments and the latest interim
  // segments. Rebuild from that list so revisions never duplicate words.
  for (const result of Array.from(results)) {
    const choices = alternativesFor(result, useVocabulary);
    if (!choices.length) continue;
    if (result.isFinal) segments.push(choices);
    else interim.push(choices);
  }
  return {segments, interim};
}

function transcriptOf(segments, selected = []) {
  return segments.map((choices, index) => choices[selected[index] ?? 0]).join('').trim();
}

export function mountVoiceInput(form) {
  const input = form.querySelector('textarea');
  const button = form.querySelector('#voice-input');
  const label = button.querySelector('span');
  const status = form.querySelector('#voice-status');
  const preview = form.querySelector('#voice-preview');
  const candidates = form.querySelector('#voice-candidates');
  const candidateList = form.querySelector('#voice-candidate-list');
  const localHintsButton = form.querySelector('#voice-local-hints');
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  let session = null;
  let phase = 'idle';
  let allowVocabularyHints = true;
  let localHintsAvailable = false;
  let installingHints = false;

  function display(next, message = '') {
    phase = next;
    label.textContent = next === 'starting' ? '取消语音'
      : next === 'listening' ? '结束语音'
      : next === 'finishing' ? '识别中…' : '语音输入';
    button.setAttribute('aria-pressed', String(next !== 'idle'));
    button.disabled = next === 'finishing' || installingHints;
    localHintsButton.disabled = next !== 'idle' || installingHints;
    status.textContent = message;
  }

  function useDictation(message = '') {
    const hint = dictationHint();
    display('idle', message && message !== hint ? message + ' ' + hint : hint);
    input.focus();
  }

  function detach(current, abort = false) {
    if (session !== current) return;
    session = null;
    clearTimeout(current.timeout);
    preview.hidden = true;
    preview.textContent = '';
    if (abort) {
      try { current.recognition.abort(); } catch {}
    }
  }

  function clearCandidates() {
    candidates.hidden = true;
    candidates.open = false;
    candidateList.replaceChildren();
  }

  input.addEventListener('input', event => {
    if (event.isTrusted) clearCandidates();
  });

  function showCandidates(segments, start, insertedText) {
    const selected = segments.map(() => 0);
    let snapshot = input.value;
    let length = insertedText.length;
    segments.forEach((choices, index) => {
      if (choices.length < 2) return;
      const field = document.createElement('label');
      const caption = document.createElement('span');
      caption.textContent = '片段 ' + (index + 1);
      const select = document.createElement('select');
      choices.forEach((text, choice) => {
        const terms = vocabularyMatches(text);
        const description = terms.length ? ' · 词汇提示 ' + terms.slice(0, 2).join('、') : '';
        select.add(new Option(text.trim() + description, String(choice)));
      });
      select.onchange = () => {
        if (input.value !== snapshot) {
          clearCandidates();
          display('idle', '输入文字已修改，可直接编辑转写内容。');
          return;
        }
        const previous = selected[index];
        selected[index] = Number(select.value);
        const text = transcriptOf(segments, selected);
        if (snapshot.length - length + text.length > input.maxLength) {
          selected[index] = previous;
          select.value = String(previous);
          display('idle', '这项候选超出了查询字数上限。');
          return;
        }
        input.setRangeText(text, start, start + length, 'preserve');
        length = text.length;
        snapshot = input.value;
        input.dispatchEvent(new Event('input', {bubbles: true}));
        display('idle', '已换成选定的候选文字，请核对后提交。');
      };
      field.append(caption, select);
      candidateList.append(field);
    });
    candidates.hidden = !candidateList.childElementCount;
  }

  function addTranscript(segments, notice) {
    const text = transcriptOf(segments);
    if (!text) {
      useDictation(notice || '没有识别到文字，可以再试一次。');
      return;
    }
    const end = input.value.length;
    const separator = end && !/\s$/.test(input.value) ? ' ' : '';
    const available = input.maxLength - end - separator.length;
    if (available < 1) {
      display('idle', '查询已达到字数上限，请编辑后再继续。');
      input.focus();
      return;
    }
    // Preserve any text typed while the microphone was active.
    input.setRangeText(separator + text.slice(0, available), end, end, 'end');
    input.dispatchEvent(new Event('input', {bubbles: true}));
    if (text.length <= available) showCandidates(segments, end + separator.length, text);
    const resultMessage = text.length > available ? '已填入可容纳的文字，请核对后提交。'
      : candidates.hidden ? '语音已转成文字，可以编辑后提交。'
        : '语音已转成文字，可展开「识别候选」更换转写片段。';
    display('idle', [notice, resultMessage].filter(Boolean).join(' '));
    input.focus();
  }

  function finish(current, notice = '', abort = false) {
    if (session !== current) return;
    detach(current, abort);
    const {segments, interim} = current;
    if (interim.length) {
      addTranscript([...segments, ...interim], [notice, '已保留尚未确认的尾句。'].filter(Boolean).join(' '));
    } else {
      addTranscript(segments, notice);
    }
  }

  function start() {
    let recognition;
    try { recognition = new Recognition(); }
    catch {
      useDictation('浏览器语音识别未能启动。');
      return;
    }
    const current = {recognition, segments: [], interim: [], timeout: null, hints: false};
    recognition.lang = 'zh-CN';
    recognition.continuous = true;
    recognition.interimResults = true;
    recognition.maxAlternatives = MAX_ALTERNATIVES;
    current.hints = allowVocabularyHints && setVocabularyHints(recognition);
    current.local = current.hints && localHintsAvailable && 'processLocally' in recognition;
    if (current.local) {
      recognition.processLocally = true;
      if ('quality' in recognition) recognition.quality = LOCAL_DICTATION.quality;
    }
    session = current;
    display('starting', '请允许使用麦克风。语音由浏览器识别，可能使用在线服务。');
    recognition.onaudiostart = () => {
      if (session !== current || phase !== 'starting') return;
      clearTimeout(current.timeout);
      display('listening', '正在连续听写，说完后点「结束语音」。');
    };
    recognition.onresult = event => {
      if (session !== current) return;
      const {segments, interim} = readResults(event.results, !current.hints);
      current.segments = segments;
      current.interim = interim;
      const text = transcriptOf([...segments, ...interim]);
      preview.textContent = text;
      preview.hidden = !text;
    };
    recognition.onend = () => {
      if (session !== current) return;
      const endedEarly = phase === 'listening' && (current.segments.length || current.interim.length);
      finish(current, endedEarly ? '浏览器结束了本次听写，可再点「语音输入」接着说。' : '');
    };
    recognition.onerror = event => {
      if (session !== current) return;
      const unsupportedHints = event.error === 'phrases-not-supported' && current.hints;
      const unavailableLocal = current.local && ['language-not-supported', 'service-not-allowed'].includes(event.error);
      if (unsupportedHints || unavailableLocal) {
        allowVocabularyHints = false;
        if (phase === 'starting' && !current.segments.length && !current.interim.length) {
          detach(current, true);
          start();
          return;
        }
      }
      const message = event.error === 'not-allowed' && !window.isSecureContext
        ? '浏览器限制了当前网页的麦克风。' : errors[event.error] || '浏览器暂时无法继续识别语音。';
      finish(current, message, true);
    };
    current.timeout = setTimeout(() => finish(current, '浏览器未能启动听写，可重试。', true), START_TIMEOUT_MS);
    try {
      recognition.start();
    } catch {
      finish(current, '浏览器语音识别未能启动。', true);
    }
  }

  if (typeof window.SpeechRecognitionPhrase === 'function'
      && typeof Recognition?.available === 'function' && typeof Recognition?.install === 'function') {
    Recognition.available(LOCAL_DICTATION).then(availability => {
      localHintsAvailable = availability === 'available';
      localHintsButton.hidden = !['downloadable', 'downloading'].includes(availability);
    }).catch(() => {});

    localHintsButton.onclick = async () => {
      if (session || installingHints) return;
      installingHints = true;
      display('idle', '正在准备普通话本地识别…');
      try {
        localHintsAvailable = await Recognition.install(LOCAL_DICTATION);
      } catch {
        localHintsAvailable = false;
      } finally {
        installingHints = false;
      }
      if (localHintsAvailable) {
        allowVocabularyHints = true;
        localHintsButton.hidden = true;
        display('idle', '本地词汇提示已启用。');
      } else {
        display('idle', '本地词汇提示暂不可用，可继续使用浏览器语音输入。');
      }
    };
  }

  button.onclick = () => {
    if (installingHints) return;
    if (!session) {
      if (!Recognition) {
        useDictation('当前浏览器使用系统听写输入。');
      } else if (input.value.length >= input.maxLength) {
        display('idle', '查询已达到字数上限，请编辑后再继续。');
      } else {
        clearCandidates();
        start();
      }
      return;
    }
    const current = session;
    if (phase === 'starting') {
      detach(current, true);
      display('idle', '语音输入已取消。');
    } else if (phase === 'listening') {
      display('finishing', '正在整理识别结果…');
      current.timeout = setTimeout(() => finish(current, '浏览器未及时返回最终结果。', true), FINISH_TIMEOUT_MS);
      try { current.recognition.stop(); }
      catch { finish(current, '浏览器未能正常结束听写。', true); }
    }
  };

  form.querySelector('#voice-dictation').onclick = () => {
    if (session) finish(session, dictationHint(), true);
    else useDictation();
  };
  return {
    readyToSubmit() {
      if (!session) return true;
      status.textContent = '请先结束语音输入，核对文字后再提交。';
      return false;
    },
    dispose() {
      if (session) detach(session, true);
      clearCandidates();
      display('idle');
    }
  };
}
