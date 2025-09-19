import os
import pandas as pd
from datetime import datetime
from django.conf import settings
import logging
from crm_app.views.ev_llma_views import process_excel

def save_to_excel(results, request=None, selected_fields=None):
    logging.info(f"save_to_excel received request.POST: {getattr(request, 'POST', {})}")  # Debug log
    df = pd.DataFrame(results)
    excel_files_in_dir = os.path.join(settings.MEDIA_ROOT, 'excel_files', 'transcribed')
    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    os.makedirs(excel_files_in_dir, exist_ok=True)
    transcribed_filename = f'EV_vehicles_{timestamp}.xlsx'
    transcribed_file_path = os.path.join(excel_files_in_dir, transcribed_filename)

    logging.info("Hi I am in savetoexcel")
    df.to_excel(transcribed_file_path, index=False)
    logging.info(f"Transcribed Excel saved at: {transcribed_file_path}")

    process_excel(transcribed_file_path, request, selected_fields) 

    if request and hasattr(request, 'session'):
        request.session['transcribed_excel'] = transcribed_filename
        request.session.modified = True
        logging.info(f"Set transcribed_excel={transcribed_filename}, Session ID: {request.session.session_key}")
    elif request:
        request.final_excel = transcribed_filename
        logging.info(f"Set request.final_excel={transcribed_filename}")