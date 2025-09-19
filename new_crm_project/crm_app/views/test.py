import asyncio
from deepgram import Deepgram
import logging
from django.core.files.storage import default_storage


logging.basicConfig(level=logging.INFO)

DEEPGRAM_API_KEY = '65c34e38949895b0006b3187ed34965f1de5f401'
deepgram = Deepgram(DEEPGRAM_API_KEY)

async def test_deepgram():
    try:
        with open("audio_files/a2_Azure_Hindi_LLAMA_20250502_113706_491.wav", "rb") as audio_file:
            audio_data = audio_file.read()
        source = {'buffer': audio_data, 'mimetype': 'audio/wav'}
        response = await deepgram.transcription.prerecorded(
            source=source,
            options={'punctuate': True, 'diarize': True, 'utterances': True, 'language': 'en'}
        )
        logging.info(f"Deepgram response: {response}")
    except Exception as e:
        logging.error(f"Deepgram test failed: {str(e)}")

asyncio.run(test_deepgram())