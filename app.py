                role = ROLE_ALIASES.get(part.get('speaker'), part.get('speaker'))
                if role not in STORY_ROLES:
                    continue
                setting = role_settings.get(role, {})
                if not isinstance(setting, dict):
                    return jsonify({'success': False, 'error': 'Invalid character setting'}), 400
                try:
                    rate = int(setting.get('speed', 0))
                    tone = int(setting.get('pitch', 0))
                except (ValueError, TypeError):
                    return jsonify({'success': False, 'error': 'Pitch and speed must be numbers'}), 400
                if not (-30 <= rate <= 30 and -20 <= tone <= 20):
                    return jsonify({'success': False, 'error': 'Pitch or speed out of range'}), 400
                part['speed_offset'] = rate
                part['pitch_offset'] = tone
        output = asyncio.run(synthesize_parts(parts, uuid.uuid4().hex))
        return send_file(output, mimetype='audio/mpeg', as_attachment=False, download_name='story-voice.mp3')
    except Exception:
        app.logger.exception('Story voice generation failed')
        return jsonify({'success': False, 'error': 'Story voice generation failed'}), 500



@app.route('/test-edge', methods=['GET'])
def test_edge():
    """Fixed, non-user-controlled synthesis diagnostic."""
    import tempfile
    path = None
    try:
        with tempfile.NamedTemporaryFile(suffix='.mp3', delete=False) as temp:
            path = temp.name

        async def generate():
            await edge_tts.Communicate(
                text='नमस्कार दोस्तों, यह एक टेस्ट आवाज है।',
                voice='hi-IN-MadhurNeural', rate='+0%', pitch='+0Hz'
            ).save(path)

        asyncio.run(generate())
        return jsonify({'status': 'success', 'bytes': os.path.getsize(path)})
    except Exception as exc:
        app.logger.exception('Edge-TTS diagnostic failed')
        return jsonify({'status': 'error', 'error_type': type(exc).__name__}), 500
    finally:
        if path and os.path.exists(path):
            os.remove(path)



# Gemini voice: isolated from legacy /tts and /story-tts routes.
# Configure GEMINI_API_KEY, GEMINI_TTS_MODEL and GEMINI_PROXY_SECRET in Render.
@app.route('/gemini-tts', methods=['POST'])
def gemini_tts():
    import base64
    import subprocess
    import tempfile
    import urllib.request
    import urllib.error
    import wave
    from flask import Response

    secret = os.environ.get('GEMINI_PROXY_SECRET', '')
    if not secret or not __import__('hmac').compare_digest(
        request.headers.get('X-TTV-Secret', ''), secret
    ):
        return jsonify({'success': False, 'error': 'Unauthorized'}), 401

    api_key = os.environ.get('GEMINI_API_KEY', '')
    model = os.environ.get('GEMINI_TTS_MODEL', '')
    if not api_key or not model:
        return jsonify({'success': False, 'error': 'Gemini API not configured'}), 503

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'success': False, 'error': 'Invalid JSON'}), 400
    spoken = clean_tts_text(str(data.get('text', '')))
    if not spoken or not has_spoken_content(spoken) or len(spoken) > 1500:
        return jsonify({'success': False, 'error': 'Enter 1–1500 characters'}), 400

    voice = str(data.get('voice', 'Charon'))
    if voice not in ('Charon', 'Kore', 'Puck', 'Aoede'):
        return jsonify({'success': False, 'error': 'Invalid voice'}), 400
    mood = str(data.get('style', 'documentary'))
    directions = {
        'documentary': 'Speak naturally with cinematic documentary narration, thoughtful pauses, expressive but believable delivery.',
        'story': 'Tell this story naturally with warm emotional variation and human-like pacing.',
        'happy': 'Speak with gentle happiness and a genuine smile in the voice.',
        'sad': 'Speak with restrained sadness and empathetic pauses.',
        'suspense': 'Speak with subtle suspense and dramatic, natural pauses.',
        'neutral': 'Speak clearly and conversationally.',
        'informative': 'Explain with engaging, precise scientific narration.',
        'inspirational': 'Narrate with warm, uplifting conviction.',
        'calm': 'Speak calmly with gentle measured pacing.',
        'professional': 'Read with clear professional broadcast delivery.'
    }
    if mood not in directions:
        return jsonify({'success': False, 'error': 'Invalid style'}), 400

    language = data.get('language', 'auto')
    languages = {'auto':'Use the language of the script.', 'en-US':'Use natural American English pronunciation for English text.', 'hi-IN':'Use natural Indian Hindi pronunciation for Hindi text.'}
    if not isinstance(language,str) or language not in languages:
        return jsonify({'error':'Invalid language'}),400
    payload = {
        'contents': [{'parts': [{'text': directions[mood] + ' ' + languages[language] + ' Do not translate or add words.' + '\n\nText to speak verbatim:\n' + spoken}]}],
        'generationConfig': {
            'responseModalities': ['AUDIO'],
            'speechConfig': {'voiceConfig': {'prebuiltVoiceConfig': {'voiceName': voice}}}
        }
    }
    url = 'https://generativelanguage.googleapis.com/v1beta/models/' + model + ':generateContent'
    req = urllib.request.Request(url, data=__import__('json').dumps(payload).encode('utf-8'),
        headers={'Content-Type': 'application/json', 'x-goog-api-key': api_key}, method='POST')
    try:
        with urllib.request.urlopen(req, timeout=110) as res:
            answer = __import__('json').load(res)
        candidate = (answer.get('candidates') or [{}])[0]
        if candidate.get('finishReason') not in (None, 'STOP'):
            app.logger.warning('Gemini incomplete output: %s', candidate.get('finishReason'))
            return jsonify({'error':'Gemini output incomplete'}),502
        parts = candidate.get('content', {}).get('parts', [])
        audio = next((p['inlineData'] for p in parts if 'inlineData' in p), None)
        if not audio:
            app.logger.warning('Gemini returned no audio')
            return jsonify({'success': False, 'error': 'No audio returned by Gemini'}), 502
        mime = audio.get('mimeType', '')
        if not mime.startswith('audio/'):
            return jsonify({'success': False, 'error': 'Unexpected Gemini audio format'}), 502
        pcm = base64.b64decode(audio['data'], validate=True)
        # Gemini speech commonly returns 24 kHz 16-bit mono PCM.
        match = re.search(r'rate=(\d+)', mime)
        rate = int(match.group(1)) if match else 24000
        if not (8000 <= rate <= 96000) or len(pcm) % 2:
            return jsonify({'success': False, 'error': 'Invalid PCM audio'}), 502
        with tempfile.TemporaryDirectory() as tempdir:
            wav_path = os.path.join(tempdir, 'speech.wav')
            mp3_path = os.path.join(tempdir, 'speech.mp3')
            with wave.open(wav_path, 'wb') as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(rate)
                wav.writeframes(pcm)
            subprocess.run([AudioSegment.converter, '-nostdin', '-loglevel', 'error', '-y',
                '-i', wav_path, '-codec:a', 'libmp3lame', '-b:a', '128k', mp3_path],
                check=True, timeout=60)
            mp3 = open(mp3_path, 'rb').read()
        return Response(mp3, mimetype='audio/mpeg', headers={
            'Content-Disposition': 'attachment; filename="gemini-voice.mp3"',
            'Cache-Control': 'no-store'})
    except TimeoutError:
        app.logger.warning('Gemini request timed out')
        return jsonify({'error':'Gemini request timed out'}),502
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        app.logger.warning('Gemini audio conversion failed')
        return jsonify({'error':'Gemini audio conversion failed'}),502
    except urllib.error.HTTPError as exc:
        # Avoid logging API keys, text, or provider response bodies.
        app.logger.warning('Gemini API returned HTTP %s', exc.code)
        return jsonify({'success': False, 'error': 'Gemini API HTTP ' + str(exc.code) + '. Check model, quota and billing.'}), 502
    except Exception:
        app.logger.exception('Gemini voice request failed')
