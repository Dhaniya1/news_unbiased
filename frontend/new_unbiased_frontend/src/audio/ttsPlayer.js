export const ALLOWED_PLAYBACK_RATES = [0.75, 1, 1.25, 1.5];

export function isSpeechSynthesisSupported() {
  return (
    typeof window !== 'undefined' &&
    'speechSynthesis' in window &&
    Boolean(window.speechSynthesis) &&
    typeof window.SpeechSynthesisUtterance === 'function'
  );
}

const POPULAR_VOICE_ORDER = [
  /google us english/i,
  /google uk english female/i,
  /google uk english male/i,
  /microsoft aria.*natural/i,
  /microsoft jenny.*natural/i,
  /microsoft guy.*natural/i,
  /^samantha\b/i,
  /^daniel\b/i,
  /microsoft zira/i,
  /microsoft david/i,
  /natural|neural/i,
  /google/i,
];

function scoreEnglishVoice(voice, originalIndex) {
  const name = (voice && voice.name) || '';
  const lang = ((voice && voice.lang) || '').toLowerCase();

  // Deprioritize robotic/basic OS fallback synths when better voices exist.
  if (/espeak|festival|speech-dispatcher|compact/i.test(name)) {
    return 1000 + originalIndex;
  }

  for (let rank = 0; rank < POPULAR_VOICE_ORDER.length; rank += 1) {
    if (POPULAR_VOICE_ORDER[rank].test(name)) {
      return rank * 10 + originalIndex * 0.01;
    }
  }

  const langTier = /en[-_](us|gb|in|au|ca)/.test(lang) ? 200 : 300;
  return langTier + originalIndex;
}

export function getRankedEnglishVoices(voices) {
  if (!Array.isArray(voices) || voices.length === 0) {
    return [];
  }
  const enVoices = voices.filter(
    (v) => v && typeof v.lang === 'string' && v.lang.toLowerCase().startsWith('en')
  );
  const pool = enVoices.length > 0 ? enVoices : voices.filter(Boolean);
  return pool
    .map((voice, idx) => ({ voice, score: scoreEnglishVoice(voice, idx) }))
    .sort((a, b) => a.score - b.score)
    .map((entry) => entry.voice);
}

export function pickEnglishVoice(voices, preferredRankIndex = 1) {
  const ranked = getRankedEnglishVoices(voices);
  if (ranked.length === 0) {
    return null;
  }
  if (ranked.length > preferredRankIndex) {
    return ranked[preferredRankIndex];
  }
  return ranked[0];
}

function splitLongTextToChunks(text, maxChars = 210) {
  const normalized = (text || '').replace(/\s+/g, ' ').trim();
  if (!normalized) {
    return [];
  }
  const sentences = normalized.match(/[^.!?]+(?:[.!?]+["']?|$)/g) || [normalized];
  const chunks = [];
  let buffer = '';

  for (const rawSentence of sentences) {
    const sentence = rawSentence.trim();
    if (!sentence) {
      continue;
    }
    if (!buffer) {
      if (sentence.length <= maxChars) {
        buffer = sentence;
      } else {
        const words = sentence.split(' ');
        let wordLine = '';
        for (const w of words) {
          if ((wordLine ? `${wordLine} ${w}` : w).length > maxChars && wordLine) {
            chunks.push(wordLine);
            wordLine = w;
          } else {
            wordLine = wordLine ? `${wordLine} ${w}` : w;
          }
        }
        if (wordLine) {
          buffer = wordLine;
        }
      }
      continue;
    }

    if (`${buffer} ${sentence}`.length <= maxChars) {
      buffer = `${buffer} ${sentence}`;
    } else {
      chunks.push(buffer);
      buffer = sentence;
    }
  }
  if (buffer) {
    chunks.push(buffer);
  }
  return chunks;
}

export function buildBriefingChunks(briefing) {
  if (!briefing) {
    return [];
  }
  const chunks = [];
  const pushTextChunks = (text, meta) => {
    const parts = splitLongTextToChunks(text);
    parts.forEach((part) => {
      chunks.push({
        text: part,
        words: Math.max(1, part.split(/\s+/).filter(Boolean).length),
        storyIndex: meta.storyIndex ?? null,
        headline: meta.headline || '',
        topic: meta.topic || '',
      });
    });
  };

  if (briefing.intro) {
    pushTextChunks(briefing.intro, {
      storyIndex: null,
      headline: 'Briefing Introduction',
      topic: 'Intro',
    });
  }

  if (Array.isArray(briefing.segments) && briefing.segments.length > 0) {
    briefing.segments.forEach((seg) => {
      if (!seg || !seg.spoken_text) {
        return;
      }
      pushTextChunks(seg.spoken_text, {
        storyIndex: seg.story_index ?? null,
        headline: seg.headline || `Story ${seg.story_index || ''}`,
        topic: seg.topic || 'Story',
      });
    });
  } else if (briefing.script) {
    pushTextChunks(briefing.script, {
      storyIndex: null,
      headline: 'Daily News Briefing',
      topic: 'Briefing',
    });
  }

  if (briefing.closing) {
    pushTextChunks(briefing.closing, {
      storyIndex: null,
      headline: 'Closing Summary',
      topic: 'Closing',
    });
  }

  return chunks;
}

/**
 * Modular Web Speech TTS adapter.
 * Keeps briefing scripts and UI playback controls decoupled so future audio providers
 * (e.g., streamed MP3/audio tracks) can replace SpeechSynthesis cleanly.
 */
export function createTtsBriefingPlayer({ onStateChange } = {}) {
  const supported = isSpeechSynthesisSupported();
  let chunks = [];
  let totalWords = 0;
  let baseTotalSeconds = 0;
  let currentChunkIdx = 0;
  let rate = 1;
  let selectedVoiceUri = null;
  let status = supported ? 'idle' : 'unsupported';
  let errorMessage = supported
    ? null
    : 'Browser speech synthesis is unavailable in this environment. You can still read the full briefing script and story summaries below.';
  let currentUtterance = null;
  let activeGeneration = 0;
  let progressTimer = null;

  const resolveVoice = () => {
    if (
      !supported ||
      !window.speechSynthesis ||
      typeof window.speechSynthesis.getVoices !== 'function'
    ) {
      return { chosen: null, ranked: [] };
    }
    try {
      const ranked = getRankedEnglishVoices(window.speechSynthesis.getVoices());
      if (selectedVoiceUri) {
        const manual = ranked.find(
          (v) => (v.voiceURI || v.name) === selectedVoiceUri
        );
        if (manual) {
          return { chosen: manual, ranked };
        }
      }
      return { chosen: pickEnglishVoice(ranked, 1), ranked };
    } catch (err) {
      return { chosen: null, ranked: [] };
    }
  };

  const getWordCountBeforeChunk = (idx) => {
    let count = 0;
    for (let i = 0; i < Math.min(idx, chunks.length); i += 1) {
      count += chunks[i].words;
    }
    return count;
  };

  const emit = () => {
    if (typeof onStateChange !== 'function') {
      return;
    }
    const activeChunk = chunks[currentChunkIdx] || null;
    const effectiveTotalSeconds = Math.max(1, Math.round(baseTotalSeconds / rate));
    const ratio =
      status === 'ended'
        ? 1
        : totalWords > 0
          ? Math.min(1, getWordCountBeforeChunk(currentChunkIdx) / totalWords)
          : 0;
    const elapsedSeconds = Math.round(effectiveTotalSeconds * ratio);
    const { chosen, ranked } = resolveVoice();

    onStateChange({
      supported,
      status,
      rate,
      progress: Math.round(ratio * 100),
      elapsedSeconds: chunks.length > 0 ? elapsedSeconds : 0,
      totalSeconds: chunks.length > 0 ? effectiveTotalSeconds : 0,
      currentStoryIndex: activeChunk ? activeChunk.storyIndex : null,
      currentHeadline: activeChunk ? activeChunk.headline : '',
      activeVoiceUri: chosen ? chosen.voiceURI || chosen.name : '',
      activeVoiceName: chosen ? chosen.name : '',
      availableVoices: ranked.map((v) => ({
        id: v.voiceURI || v.name,
        name: v.name,
        lang: v.lang,
      })),
      errorMessage,
    });
  };

  const clearTimer = () => {
    if (progressTimer !== null) {
      clearInterval(progressTimer);
      progressTimer = null;
    }
  };

  const cancelSpeech = () => {
    activeGeneration += 1;
    currentUtterance = null;
    clearTimer();
    if (supported && window.speechSynthesis && typeof window.speechSynthesis.cancel === 'function') {
      try {
        window.speechSynthesis.cancel();
      } catch (err) {
        // Ignore browser cancel errors cleanly.
      }
    }
  };

  const speakCurrentChunk = (generationToken) => {
    if (!supported || generationToken !== activeGeneration) {
      return;
    }
    if (currentChunkIdx >= chunks.length) {
      clearTimer();
      currentUtterance = null;
      status = 'ended';
      emit();
      return;
    }

    const chunk = chunks[currentChunkIdx];
    const utterance = new window.SpeechSynthesisUtterance(chunk.text);
    const { chosen: chosenVoice } = resolveVoice();
    utterance.voice = chosenVoice || null;
    utterance.lang = (chosenVoice && chosenVoice.lang) || 'en-US';
    utterance.rate = rate;

    utterance.onend = () => {
      if (generationToken !== activeGeneration || status !== 'playing') {
        return;
      }
      currentChunkIdx += 1;
      if (currentChunkIdx >= chunks.length) {
        clearTimer();
        currentUtterance = null;
        status = 'ended';
        emit();
      } else {
        emit();
        speakCurrentChunk(generationToken);
      }
    };

    utterance.onerror = (event) => {
      if (generationToken !== activeGeneration) {
        return;
      }
      const errType = event && event.error ? String(event.error) : '';
      if (errType === 'canceled' || errType === 'interrupted') {
        return;
      }
      clearTimer();
      currentUtterance = null;
      status = 'error';
      errorMessage = 'Audio playback was interrupted by browser speech synthesis.';
      emit();
    };

    currentUtterance = utterance;
    window.speechSynthesis.speak(utterance);
  };

  const load = (briefing) => {
    cancelSpeech();
    chunks = buildBriefingChunks(briefing);
    totalWords = chunks.reduce((acc, c) => acc + c.words, 0);
    const estSec =
      briefing && typeof briefing.estimated_duration_seconds === 'number'
        ? briefing.estimated_duration_seconds
        : Math.max(20, Math.round(totalWords / 2.45));
    baseTotalSeconds = Math.max(10, estSec);
    currentChunkIdx = 0;
    status = supported ? 'idle' : 'unsupported';
    errorMessage = supported
      ? null
      : 'Browser speech synthesis is unavailable in this environment. You can still read the full briefing script and story summaries below.';
    emit();
  };

  const play = () => {
    if (!supported || chunks.length === 0) {
      return;
    }
    if (status === 'paused' && currentUtterance) {
      status = 'playing';
      errorMessage = null;
      try {
        window.speechSynthesis.resume();
      } catch (err) {
        cancelSpeech();
        const token = activeGeneration;
        status = 'playing';
        speakCurrentChunk(token);
      }
      emit();
      return;
    }
    if (status === 'ended') {
      currentChunkIdx = 0;
    }
    cancelSpeech();
    const token = activeGeneration;
    status = 'playing';
    errorMessage = null;
    emit();
    speakCurrentChunk(token);
  };

  const pause = () => {
    if (!supported || status !== 'playing') {
      return;
    }
    status = 'paused';
    try {
      window.speechSynthesis.pause();
    } catch (err) {
      // Some environments throw on pause; fallback cancels active chunk safely cleanly.
    }
    emit();
  };

  const restart = () => {
    if (!supported || chunks.length === 0) {
      return;
    }
    currentChunkIdx = 0;
    cancelSpeech();
    const token = activeGeneration;
    status = 'playing';
    errorMessage = null;
    emit();
    speakCurrentChunk(token);
  };

  const jumpToStory = (storyIndex) => {
    if (chunks.length === 0) {
      return;
    }
    const targetIdx = chunks.findIndex((c) => c.storyIndex === storyIndex);
    if (targetIdx === -1) {
      return;
    }
    currentChunkIdx = targetIdx;
    cancelSpeech();
    if (!supported) {
      status = 'unsupported';
      emit();
      return;
    }
    const token = activeGeneration;
    status = 'playing';
    errorMessage = null;
    emit();
    speakCurrentChunk(token);
  };

  const seekToProgress = (ratio) => {
    if (chunks.length === 0) {
      return;
    }
    const numeric = Number(ratio);
    const clampedRatio = Number.isFinite(numeric)
      ? Math.max(0, Math.min(1, numeric))
      : 0;

    let targetIdx = 0;
    if (clampedRatio >= 0.995) {
      targetIdx = chunks.length - 1;
    } else if (clampedRatio > 0 && totalWords > 0) {
      const targetWordOffset = clampedRatio * totalWords;
      let cumulativeWords = 0;
      for (let i = 0; i < chunks.length; i += 1) {
        cumulativeWords += chunks[i].words;
        if (cumulativeWords >= targetWordOffset) {
          targetIdx = i;
          break;
        }
      }
    }

    currentChunkIdx = targetIdx;
    cancelSpeech();
    if (!supported) {
      status = 'unsupported';
      emit();
      return;
    }
    const token = activeGeneration;
    status = 'playing';
    errorMessage = null;
    emit();
    speakCurrentChunk(token);
  };

  const setRate = (nextRate) => {
    const numeric = Number(nextRate);
    if (!ALLOWED_PLAYBACK_RATES.includes(numeric)) {
      return;
    }
    rate = numeric;
    if (status === 'playing' && supported && chunks.length > 0) {
      cancelSpeech();
      const token = activeGeneration;
      status = 'playing';
      speakCurrentChunk(token);
    } else {
      emit();
    }
  };

  const setVoice = (voiceId) => {
    selectedVoiceUri = voiceId || null;
    if (status === 'playing' && supported && chunks.length > 0) {
      cancelSpeech();
      const token = activeGeneration;
      status = 'playing';
      speakCurrentChunk(token);
    }
    emit();
  };

  const handleVoicesChanged = () => {
    emit();
  };

  if (
    supported &&
    window.speechSynthesis &&
    typeof window.speechSynthesis.addEventListener === 'function'
  ) {
    window.speechSynthesis.addEventListener('voiceschanged', handleVoicesChanged);
  }

  const stop = () => {
    cancelSpeech();
    currentChunkIdx = 0;
    status = supported ? 'idle' : 'unsupported';
    emit();
  };

  const destroy = () => {
    cancelSpeech();
    if (
      supported &&
      window.speechSynthesis &&
      typeof window.speechSynthesis.removeEventListener === 'function'
    ) {
      window.speechSynthesis.removeEventListener('voiceschanged', handleVoicesChanged);
    }
    chunks = [];
    totalWords = 0;
  };

  return {
    load,
    play,
    pause,
    restart,
    jumpToStory,
    seekToProgress,
    setRate,
    setVoice,
    stop,
    destroy,
  };
}
