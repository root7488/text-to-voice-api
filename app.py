from flask import Flask, request, jsonify, send_file
from flask_cors import CORS
import edge_tts
import asyncio
import os
import re
import uuid
import logging
from edge_tts.exceptions import NoAudioReceived
from pydub import AudioSegment
import imageio_ffmpeg

app = Flask(__name__)
CORS(app)
app.logger.setLevel(logging.INFO)
MAX_CHARACTERS = 10000
AUDIO_FOLDER = 'audio'
os.makedirs(AUDIO_FOLDER, exist_ok=True)
AudioSegment.converter = imageio_ffmpeg.get_ffmpeg_exe()

VOICES = {'female': 'hi-IN-SwaraNeural', 'male': 'hi-IN-MadhurNeural'}
SPEEDS = {'slow': -20, 'normal': 0, 'fast': 20}
PITCHES = {'low': -10, 'normal': 0, 'high': 10}
# Style variants share the same two Hindi voice identities.
VOICE_STYLES = {
    'male1': ('male', 0, 0), 'male2': ('male', -8, -22), 'male3': ('male', 10, 12),
    'female1': ('female', 0, 0), 'female2': ('female', -9, -8), 'female3': ('female', 9, 16),
}
ROLE_STYLES = {'पापा':'male2','पिता':'male2','दादा':'male2','नाना':'male2', 'बेटा':'male3','लड़का':'male3','भाई':'male3', 'मम्मी':'female1','माँ':'female1','मां':'female1','माता':'female1','दादी':'female2','नानी':'female2','बेटी':'female3','लड़की':'female3','बहन':'female3'}

# Manual story controls: offsets in percentage points (rate) and Hz (pitch).
# Accepted role labels match the explicit role detector in story_chunks().
STORY_ROLES = ['पापा', 'मम्मी', 'बेटा', 'बेटी', 'दादा', 'दादी']
ROLE_ALIASES = {'पिता':'पापा','डैडी':'पापा','डैड':'पापा','बाप':'पापा',
                'माँ':'मम्मी','मां':'मम्मी','माता':'मम्मी',
                'लड़का':'बेटा','भाई':'बेटा','लड़की':'बेटी','बहन':'बेटी',
                'नाना':'दादा','नानी':'दादी'}

EMOTIONS = {
    'normal': {'rate': 0, 'pitch': 0, 'volume': 0},
    'happy': {'rate': 12, 'pitch': 8, 'volume': 5},
    'sad': {'rate': -15, 'pitch': -8, 'volume': -5},
    'angry': {'rate': 15, 'pitch': 5, 'volume': 10},
    'fear': {'rate': 8, 'pitch': 12, 'volume': -3},
    'excited': {'rate': 20, 'pitch': 10, 'volume': 8},
    'loving': {'rate': -8, 'pitch': 5, 'volume': -2},
}
EMOTION_WORDS = {
    'happy': ['खुश', 'खुशी', 'मुस्कुर', 'हँस', 'हंस', 'प्यार', 'प्रेम', 'सुंदर', 'खूबसूरत', 'आनंद', 'बधाई', 'सफल', 'जीत', 'happy', 'love', 'smile', 'beautiful', 'wonderful', 'joy'],
    'sad': ['दुख', 'दुःख', 'दुखी', 'उदास', 'रोना', 'रोया', 'रोई', 'आँसू', 'आंसू', 'अकेला', 'अकेली', 'मौत', 'मर गया', 'खो दिया', 'बिछड़', 'sad', 'cry', 'alone', 'death', 'pain', 'sorry'],
    'angry': ['गुस्सा', 'क्रोध', 'नफरत', 'चुप रहो', 'बंद करो', 'हिम्मत कैसे', 'ऐसा क्यों', 'गलत किया', 'angry', 'hate', 'stop', 'shut up'],
    'fear': ['डर', 'डरा', 'डरी', 'भय', 'खतरा', 'बचाओ', 'भूत', 'अचानक', 'चीख', 'कांप', 'fear', 'scared', 'danger', 'help', 'ghost'],
    'excited': ['वाह', 'कमाल', 'शानदार', 'बहुत बढ़िया', 'जल्दी', 'यकीन नहीं', 'जीत गए', 'मजा आ गया', 'wow', 'amazing', 'awesome', 'excited', 'fantastic'],
    'loving': ['प्यार से', 'स्नेह से', 'दुलार', 'ममता', 'lovingly', 'gently'],
}

# Explicit family roles are more reliable than guessing gender from arbitrary names.
ROLE_GENDERS = {
    'पापा': 'male', 'पिता': 'male', 'बाप': 'male', 'डैडी': 'male', 'डैड': 'male',
    'बेटा': 'male', 'लड़का': 'male', 'भाई': 'male', 'दादा': 'male', 'नाना': 'male',
    'चाचा': 'male', 'मामा': 'male', 'अंकल': 'male', 'पति': 'male',
    'मम्मी': 'female', 'माँ': 'female', 'मां': 'female', 'माता': 'female',
    'बेटी': 'female', 'लड़की': 'female', 'बहन': 'female', 'दादी': 'female',
    'नानी': 'female', 'चाची': 'female', 'मामी': 'female', 'आंटी': 'female', 'पत्नी': 'female',
}
ROLE_PATTERN = re.compile('|'.join(re.escape(x) for x in sorted(ROLE_GENDERS, key=len, reverse=True)))
SPEECH_PATTERN = re.compile(r'(?:ने\s+)?(?:गुस्से\s+में\s+|डरते\s+हुए\s+|खुशी\s+से\s+|प्यार\s+से\s+|धीरे\s+से\s+|रोते\s+हुए\s+)?(?:कहा|बोला|बोली|पूछा|चिल्लाया|चिल्लाई|जवाब\s+दिया|समझाया|बताया|कहने\s+लगा|कहने\s+लगी)')
QUOTES = re.compile(r'["“‘](.*?)["”’]', re.DOTALL)


def clamp(value, minimum, maximum):
    return max(minimum, min(value, maximum))


def detect_emotion(sentence):
    text = sentence.lower()
    scores = {key: 0 for key in EMOTION_WORDS}
    for emotion, words in EMOTION_WORDS.items():
        for word in words:
            if word in text:
                scores[emotion] += 1
    if sentence.count('!'):
        scores['excited'] += 1
    if sentence.count('!') >= 2:
        scores['excited'] += 1
    highest = max(scores, key=scores.get)
    return highest if scores[highest] else 'normal'


def clean_tts_text(text):
    """Remove visual formatting without removing spoken Hindi/English content."""
    text = re.sub(r'(?m)^\s{0,3}#{1,6}\s*', '', text)
    text = re.sub(r'\*{1,3}([^*\n]+)\*{1,3}', r'\1', text)
    text = re.sub(r'(?m)^\s*[-*]\s+', '', text)
    text = re.sub(r'\.{2,}|…+', '। ', text)
    # Keep letters, combining marks, numbers, quotes and spoken punctuation;
