"""TGA Operator App v2 — NiceGUI.

Run:  python main.py
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

# ── Update helper mode ────────────────────────────────────────
# The EXE relaunches ITSELF to install an update. PyInstaller's onefile
# bootloader validates the parent process on start, so this process has to stay
# alive for the whole session of the new build - a cmd script that ends at once
# made the new build die with "security validation failure: failed to obtain
# executable path for parent process" and left the unpacked directory behind.
# This dispatch happens before any UI import, so helper mode costs a second.
if '--relaunch' in sys.argv:
    import update_relaunch

    _i = sys.argv.index('--relaunch')
    raise SystemExit(update_relaunch.main(['update_relaunch'] + sys.argv[_i + 1:]))

from nicegui import ui, run

from backend import (Backend, DEFAULT_CONFIG, by_registration, STATUS_LABELS,
                     STATUSES, i18n, save_config, internal_slot_range, internal_slots)
from nomad_client import NomadClient, NomadApiError
import ui_board
import ui_list
import ui_detail
from ui_common import selected, clear_selection, _
import updater
import search_index
from version import APP_VERSION

backend = Backend()

# ── i18n: all UI strings, resolved via the config language ────
STRINGS = {
    'app_title': {'en': 'TGA Operator', 'de': 'TGA Operator'},
    'tab_board': {'en': 'Board', 'de': 'Board'},
    'tab_list': {'en': 'List', 'de': 'Liste'},
    'tab_settings': {'en': 'Settings', 'de': 'Einstellungen'},
    'tab_log': {'en': 'Log', 'de': 'Log'},
    'dark': {'en': 'Dark', 'de': 'Dunkel'},
    'appearance_lang': {'en': 'Appearance & Language', 'de': 'Darstellung & Sprache'},
    'language': {'en': 'Language', 'de': 'Sprache'},
    'dark_mode': {'en': 'Dark mode', 'de': 'Dunkelmodus'},
    'instrument': {'en': 'Instrument', 'de': 'Instrument'},
    # Instrument setup used to be hard-coded in the board; it lives here now
    # so the operator can change the pan size without a rebuild.
    'pan_positions': {'en': 'Pan positions', 'de': 'Pan-Positionen'},
    'pan_positions_hint': {'en': 'How many crucible positions the board has (1-100).',
                           'de': 'Wie viele Tiegelplaetze das Board hat (1-100).'},
    'default_gas': {'en': 'Default purge gas', 'de': 'Standard-Spuelgas'},
    'default_gas_hint': {'en': 'Purge gas a new sample gets. Switching the gas loads its flow profile.',
                         'de': 'Spuelgas fuer neue Proben. Ein Gaswechsel laedt dessen Flussprofil.'},
    'sample_flow': {'en': 'Sample flow (mL/min)', 'de': 'Proben-Fluss (mL/min)'},
    'balance_flow': {'en': 'Balance flow (mL/min)', 'de': 'Waagen-Fluss (mL/min)'},
    'reserve_flow': {'en': 'Reserve flow (mL/min)', 'de': 'Reserve-Fluss (mL/min)'},
    'flows_hint': {'en': 'Defaults for a new sample. A sample can carry its own gas and flows.',
                   'de': 'Defaults fuer eine neue Probe. Eine Probe kann eigenes Gas und Fluesse tragen.'},
    'measured_shown': {'en': 'Measured entries shown', 'de': 'Gemessene Eintraege anzeigen'},
    'measured_shown_hint': {'en': 'How many measured entries the Measured column shows (5-200).',
                            'de': 'Wie viele gemessene Eintraege die Spalte Gemessen zeigt (5-200).'},
    'nomad_conn': {'en': 'NOMAD Connection', 'de': 'NOMAD Verbindung'},
    'nomad_url': {'en': 'NOMAD URL', 'de': 'NOMAD URL'},
    'api_token': {'en': 'API Token (PAT)', 'de': 'API Token (PAT)'},
    'ssl_verify': {'en': 'SSL verify', 'de': 'SSL verify'},
    'ssl_verify_hint': {'en': 'Check the server certificate. Turn off for a self-signed lab server.',
                        'de': 'Server-Zertifikat pruefen. Aus fuer selbstsignierten Lab-Server.'},
    'auto_dl': {'en': 'Auto-download .tprc', 'de': 'Auto-Download .tprc'},
    'auto_dl_hint': {'en': 'Load the .tprc of a new sample into the TPRC folder by itself.',
                      'de': 'Laedt die .tprc neuer Proben selbst in den TPRC-Ordner.'},
    'auto_up': {'en': 'Auto-upload results', 'de': 'Ergebnisse automatisch hochladen'},
    'auto_up_hint': {'en': 'Upload result files from the results folder and trigger processing.',
                      'de': 'Ergebnis-Dateien aus dem Ergebnis-Ordner hochladen und Processing starten.'},
    'auto_measured': {'en': 'Auto-mark measured', 'de': 'Automatisch als gemessen markieren'},
    'auto_measured_hint': {'en': 'A sample with a result file counts as measured, no click needed.',
                            'de': 'Probe mit Ergebnis-Datei gilt als gemessen, ohne Klick.'},
    'debug_hint': {'en': 'Demo data instead of the real server. No PAT needed.',
                   'de': 'Demo-Daten statt echtem Server. Kein PAT noetig.'},
    'update_check_hint': {'en': 'Look at the release feed once per start.',
                           'de': 'Beim Start einmal im Release-Feed nachsehen.'},
    'advanced': {'en': 'Advanced', 'de': 'Erweitert'},
    'trios_dirs': {'en': 'TRIOS folders', 'de': 'TRIOS Ordner'},
    'import_dir': {'en': 'TPRC folder', 'de': 'TPRC-Ordner'},
    'export_dir': {'en': 'Results folder', 'de': 'Ergebnis-Ordner'},
    'poll_interval': {'en': 'Poll interval (s)', 'de': 'Poll-Intervall (s)'},
    'save': {'en': 'Save', 'de': 'Speichern'},
    'connect_load': {'en': 'Connect + Load', 'de': 'Verbinden + Laden'},
    'saved': {'en': 'Settings saved', 'de': 'Einstellungen gespeichert'},
    'save_failed': {'en': 'Save failed: ', 'de': 'Speichern fehlgeschlagen: '},
    'sync': {'en': 'Syncing…', 'de': 'Sync…'},
    # DIT-286: manual refresh in the tab toolbar. The poll timer stays as it
    # is; this is the "sync NOW" button, and the toast reports what it fetched.
    'refresh_now': {'en': 'Refresh now', 'de': 'Jetzt aktualisieren'},
    'refresh_done': {'en': '{n} uploads fetched', 'de': '{n} Uploads geladen'},
    # DIT-288: open the TPRC folder in Explorer. The folder may not exist on a
    # fresh machine; it is created before opening, and a failure is a toast.
    'open_folder': {'en': 'Open TPRC folder', 'de': 'TPRC-Ordner öffnen'},
    'open_folder_missing': {'en': 'No TPRC folder configured (Settings)',
                            'de': 'Kein TPRC-Ordner eingestellt (Einstellungen)'},
    'open_folder_failed': {'en': 'Could not open folder: ',
                           'de': 'Ordner konnte nicht geöffnet werden: '},
    'loading_samples': {'en': 'Loading samples…', 'de': 'Lade Proben…'},
    'selected': {'en': 'selected', 'de': 'ausgewählt'},
    'dl_tprc': {'en': '⬇ Load .tprc', 'de': '⬇ .tprc laden'},
    'batch_tseq': {'en': 'Batch .tseq', 'de': 'Batch .tseq'},
    # One .tseq for the whole pan, no selection needed. The operator works in
    # pans: what is in the instrument is exactly what belongs in one run.
    'download_pan_short': {'en': 'Sequence', 'de': 'Sequenz'},
    'download_pan_nothing': {'en': 'Nothing on the pan yet',
                             'de': 'Noch nichts im Pan'},
    'assign_slots_short': {'en': 'Assign', 'de': 'Zuteilen'},
    'assign_slots_nothing': {'en': 'Nothing waiting for a position',
                             'de': 'Nichts wartet auf eine Position'},
    'search_all_placeholders': {'en': 'Sample, pan, requester…',
                                'de': 'Probe, Pan, Antragsteller…'},
    'search_group_views': {'en': 'All areas', 'de': 'Alle Bereiche'},
    'search_group_settings': {'en': 'Settings', 'de': 'Einstellungen'},
    'search_group_samples': {'en': 'Samples', 'de': 'Proben'},    'download_pan': {'en': 'Download this pan ({n})', 'de': 'Diesen Pan laden ({n})'},
    'download_pan_empty': {'en': 'Download this pan', 'de': 'Diesen Pan laden'},
    'download_pan_hint': {'en': 'One .tseq for every sample in the pan, in pan order',
                          'de': 'Eine .tseq fuer alle Proben im Pan, in Pan-Reihenfolge'},
    'download_pan_no_slot': {'en': 'Nothing is in the pan yet - assign a slot first',
                             'de': 'Im Pan liegt noch nichts - zuerst einen Slot vergeben'},
    # DIT-290: the batch is written straight into the configured TPRC folder.
    # There is no browser download (that would start in the Windows profile and
    # cannot be pointed at another folder portably), so the toast says where the
    # file landed - the operator opens that folder from Explorer / DIT-288.
    'batch_done': {'en': 'Batch written: {name} ({n} procedures) in {folder}',
                   'de': 'Batch geschrieben: {name} ({n} Ablaeufe) in {folder}'},
    'assign_slots': {'en': '◫ Assign slots', 'de': '◫ Slots zuweisen'},
    # The button numbers every waiting sample; the order is the registration
    # date, and numbering starts after the first slots reserved for internal use.
    'slots_assigned': {'en': 'slots assigned (registration order)',
                       'de': 'Slots zugewiesen (nach Eingang)'},
    'slots_external_hint': {'en': 'The first slots are reserved for internal use',
                            'de': 'Die ersten Plaetze sind fuer die interne Nutzung reserviert'},
    'external_slots': {'en': 'Reserved for internal use', 'de': 'Fuer die interne Nutzung reserviert'},
    'external_slots_hint': {'en': 'How many of the first slots the lab keeps free for '
                                  'internal measurements. Pan numbering starts after them.',
                            'de': 'Wie viele der ersten Plaetze die Gruppe fuer interne '
                                  'Messungen freihaelt. Die Pan-Nummerierung beginnt danach.'},
    'up_tri': {'en': '⬆ Upload .tri', 'de': '⬆ .tri hochladen'},
    'no_tga': {'en': 'No TGA uploads yet — click Sync.', 'de': 'Noch keine TGA-Uploads — Sync klicken.'},
    'filter_ph': {'en': 'Filter (Sample, Procedure, Author)…', 'de': 'Filter (Sample, Procedure, Author)…'},
    'all_statuses': {'en': 'All status', 'de': 'Alle Status'},
    'samples': {'en': 'samples', 'de': 'Proben'},
    'click_sort': {'en': 'Click to sort', 'de': 'Klicken zum Sortieren'},
    # DIT-287: one persisted date order for board and list.
    'sort_by_date': {'en': 'Sort by date', 'de': 'Nach Datum sortieren'},
    'sort_newest': {'en': 'Newest first', 'de': 'Neueste zuerst'},
    'sort_oldest': {'en': 'Oldest first', 'de': 'Aelteste zuerst'},
    'details_tooltip': {'en': 'Click for details', 'de': 'Klicken für Details'},
    'sample_id_label': {'en': 'Sample ID', 'de': 'Proben-ID'},
    # Short sample id (first chars of the upload_id) shown on every card.
    # This one is read by the OPERATOR, so it only explains what the code is -
    # the instruction to write it belongs in the form (tga-forms/app.py).
    'sample_id_tooltip': {
        'en': 'Sample ID - the code written on the sample',
        'de': 'Proben-ID - die Kennung auf der Probe'},
    'metadata': {'en': 'Metadata', 'de': 'Metadaten'},
    'segments': {'en': 'Segments', 'de': 'Segmente'},
    'no_segments': {'en': 'No segments defined.', 'de': 'Keine Segmente hinterlegt.'},
    'files': {'en': 'Files', 'de': 'Dateien'},
    'open_nomad': {'en': 'Open in NOMAD', 'de': 'NOMAD öffnen'},
    'nomad_na': {'en': 'NOMAD link n/a', 'de': 'NOMAD-Link n/a'},
    'no_selection': {'en': 'No sample selected — click a card.', 'de': 'Keine Probe ausgewählt — klicke eine Karte an.'},
    'close_detail': {'en': 'Close detail panel', 'de': 'Detail-Panel schließen'},
    'not_found': {'en': 'Sample not found.', 'de': 'Probe nicht gefunden.'},
    'uploaded': {'en': 'uploaded', 'de': 'hochgeladen'},
    'ready': {'en': 'ready', 'de': 'bereit'},
    'download_failed': {'en': 'Download failed: ', 'de': 'Download fehlgeschlagen: '},
    'status': {'en': 'Status', 'de': 'Status'},
    'queue_no_slot': {'en': 'Queue (no slot)', 'de': 'Queue (ohne Slot)'},
    'debug_mode': {'en': 'Debug mode (demo data)', 'de': 'Debug-Modus (Demo-Daten)'},
    'connect_warn': {'en': 'NOMAD URL + PAT not configured (Settings tab)',
                     'de': 'NOMAD URL + PAT nicht konfiguriert (Einstellungen-Tab)'},
    'connected': {'en': 'Connected to NOMAD', 'de': 'Verbunden mit NOMAD'},
    'conn_failed': {'en': 'Connection failed: ', 'de': 'Verbindung fehlgeschlagen: '},
    'uploads': {'en': 'uploads', 'de': 'Uploads'},
    'no_upload_id': {'en': 'No upload dragged', 'de': 'Kein Upload mitgezogen'},
    'slot_released': {'en': 'released its pan slot', 'de': 'hat den Pan-Slot freigegeben'},
    'stays_slot': {'en': 'stays in slot', 'de': 'bleibt in Slot'},
    'pan_full': {'en': 'Pan is full', 'de': 'Pan ist voll'},
    'to_slot_auto': {'en': '(auto)', 'de': '(auto)'},
    'status_to': {'en': 'Status → ', 'de': 'Status → '},
    'downloads_done': {'en': 'Downloads done', 'de': 'Downloads fertig'},
    'download': {'en': 'Download', 'de': 'Download'},
    # Detail panel download button: the file lands in a folder, so say which.
    'dl_saved_in': {'en': 'Saved: {name} in {folder}',
                    'de': 'Gespeichert: {name} in {folder}'},
    'dl_already_in': {'en': 'Already in the TPRC folder: {name} ({folder})',
                      'de': 'Liegt schon im TPRC-Ordner: {name} ({folder})'},
    'dl_failed': {'en': 'failed:', 'de': 'fehlgeschlagen:'},
    'not_enough_slots': {'en': 'Not enough free slots', 'de': _('not_enough_slots')},
    'result_uploaded': {'en': 'Result uploaded + processing triggered',
                        'de': 'Ergebnis hochgeladen + Processing getriggert'},
    'up_failed': {'en': 'upload failed:', 'de': 'Upload fehlgeschlagen:'},
    'updates': {'en': 'Updates', 'de': 'Updates'},
    'update_avail': {'en': 'Update available', 'de': 'Update verfuegbar'},
    'update_none': {'en': 'No update - this is the newest version',
                    'de': 'Kein Update - das ist die neueste Version'},
    'update_check': {'en': 'Check for updates at start',
                     'de': 'Beim Start nach Updates suchen'},
    'update_now': {'en': 'Check now', 'de': 'Jetzt pruefen'},
    'update_install': {'en': 'Download and restart',
                       'de': 'Laden und neu starten'},
    'update_open': {'en': 'Release page', 'de': 'Release-Seite'},
    'update_note': {'en': 'The app closes, replaces its file and starts again. '
                          'Do this between two measurements.',
                    'de': 'Die App schliesst, ersetzt ihre Datei und startet neu. '
                          'Zwischen zwei Messungen ausfuehren.'},
    'update_dev': {'en': 'Download works, installing only in the EXE',
                   'de': 'Download ok, Installation nur in der EXE'},
    # ── Request flags (metallic / mass spec) ──
    'flag_metal': {'en': 'Metallic sample - request only, alumina crucible',
                   'de': 'Metallische Probe - nur auf Anfrage, Aluminium-Tiegel'},
    'flag_metal_long': {'en': 'Metallic sample. Only accepted on request, and the '
                              'alumina crucible may have to be ordered first.',
                        'de': 'Metallische Probe. Nur auf Anfrage, und der '
                              'Aluminium-Tiegel muss ggf. erst bestellt werden.'},
    'flag_ms': {'en': 'Mass spectrometer coupled', 'de': 'Massenspektrometer gekoppelt'},
    'flag_ms_long': {'en': 'Mass spectrometer coupled. Manual workflow: the coupling '
                           'has to be prepared before the run.',
                     'de': 'Massenspektrometer gekoppelt. Manueller Ablauf: die '
                           'Kopplung muss vor dem Lauf vorbereitet werden.'},
    # ── Purge gas per sample ──
    'gas_title': {'en': 'Purge gas for this sample', 'de': 'Spuelgas fuer diese Probe'},
    'gas_label': {'en': 'Gas', 'de': 'Gas'},
    'flow_sample': {'en': 'Sample (mL/min)', 'de': 'Probe (mL/min)'},
    'flow_balance': {'en': 'Balance (mL/min)', 'de': 'Waage (mL/min)'},
    'gas_hint': {'en': 'Default comes from Settings. Changing the gas loads its flow '
                       'profile; a flow you edit here stays for this sample only.',
                 'de': 'Der Standard kommt aus den Einstellungen. Ein Gaswechsel laedt '
                       'dessen Flussprofil; ein hier geaenderter Fluss gilt nur fuer '
                       'diese Probe.'},
    # ── Operator identity (DIT-209) ──
    'op_who': {'en': 'Who is at the instrument?', 'de': 'Wer steht am Geraet?'},
    'op_explain': {'en': 'Signing in with your NOMAD account records who ran a '
                         'measurement: every comment, every upload and the NOMAD '
                         'entry carry that account.',
                   'de': 'Die Anmeldung mit dem NOMAD-Konto haelt fest, wer eine '
                         'Messung gefahren hat: jeder Kommentar, jeder Upload und '
                         'der NOMAD-Eintrag tragen dieses Konto.'},
    'op_login_steps': {'en': 'A browser window opens. Sign in there as usual, then '
                             'come back - the app takes over by itself.',
                       'de': 'Es oeffnet sich ein Browserfenster. Dort wie gewohnt '
                             'anmelden, dann zurueckkommen - die App uebernimmt von '
                             'selbst.'},
    'op_signin_nomad': {'en': 'Sign in with NOMAD', 'de': 'Mit NOMAD anmelden'},
    'op_current_name': {'en': 'Signed in: {name}', 'de': 'Angemeldet: {name}'},
    'op_browser_hint': {'en': 'If no window opened, use this address: {url}',
                        'de': 'Falls kein Fenster aufging, diese Adresse nutzen: {url}'},
    'op_login_receiving': {'en': 'Taking over the sign-in…',
                           'de': 'Anmeldung wird uebernommen…'},
    'op_welcome': {'en': 'Signed in as {name}', 'de': 'Angemeldet als {name}'},
    'op_bad_token': {'en': 'That was not a valid operator token. Please sign in '
                           'again.',
                     'de': 'Das war kein gueltiger Operator-Token. Bitte erneut '
                           'anmelden.'},
    'op_token_rejected': {'en': 'NOMAD rejected the token ({err}). It may have been '
                                'revoked - sign in again.',
                          'de': 'NOMAD hat den Token abgelehnt ({err}). Er wurde '
                                'vielleicht gesperrt - bitte erneut anmelden.'},
    'op_signout': {'en': 'Sign out', 'de': 'Abmelden'},
    'op_current': {'en': 'Operator', 'de': 'Operator'},
    'op_manage': {'en': 'Operator account', 'de': 'Operator-Konto'},
    'op_since': {'en': 'signed in since', 'de': 'angemeldet seit'},
    'op_not_signed_in': {'en': 'Nobody is signed in on this installation.',
                         'de': 'Auf dieser Installation ist niemand angemeldet.'},
    'op_account_hint': {'en': 'The account comes from the NOMAD login. Tokens for it '
                              'are created and revoked on the admin page of the TGA '
                              'form (Operator access tokens).',
                        'de': 'Das Konto stammt aus der NOMAD-Anmeldung. Token dafuer '
                              'werden auf der Admin-Seite des TGA-Formulars angelegt '
                              'und gesperrt (Operator access tokens).'},
    'cancel': {'en': 'Cancel', 'de': 'Abbrechen'},
    # ── Comments (operator writes here, requester note is read-only) ──
    'comments_title': {'en': 'Comments', 'de': 'Kommentare'},
    'comments_from_requester': {'en': 'From the requester', 'de': 'Vom Antragsteller'},
    'comments_operator': {'en': 'Written by the operator', 'de': 'Vom Operator'},
    'comments_none': {'en': 'No comment with the request.',
                      'de': 'Kein Kommentar zum Antrag.'},
    'comments_placeholder': {'en': 'Note for this sample (saved here, in the results '
                                   'folder and in the NOMAD entry)',
                             'de': 'Notiz zu dieser Probe (hier, im Ergebnis-Ordner und '
                                   'im NOMAD-Eintrag)'},
    'comments_save': {'en': 'Save comment', 'de': 'Kommentar speichern'},
    'comments_saved': {'en': 'Comment saved', 'de': 'Kommentar gespeichert'},
    'comments_nomad_failed': {'en': 'Comment saved locally and in the results folder, '
                                    'but NOMAD did not accept it',
                              'de': 'Kommentar lokal und im Ergebnis-Ordner gespeichert, '
                                    'NOMAD hat ihn nicht angenommen'},
    'comments_local_failed': {'en': 'Comment could not be saved',
                              'de': 'Kommentar konnte nicht gespeichert werden'},
    # ── Bulk actions (Ctrl+A, move, unassign) ──
    'bulk_move': {'en': 'Move to', 'de': 'Verschieben nach'},
    'bulk_clear_slot': {'en': 'Clear slot', 'de': 'Slot freigeben'},
    'bulk_clear_slot_done': {'en': 'Slot cleared', 'de': 'Slot freigegeben'},
    'bulk_select_all': {'en': 'Select all in this column', 'de': 'Alle in dieser Spalte'},
    'bulk_no_result': {'en': 'No result uploaded yet - marking as measured anyway.',
                       'de': 'Noch kein Ergebnis hochgeladen - trotzdem als gemessen '
                             'markieren.'},
    # ── Slot field on the card ──
    'no_slot': {'en': 'no slot', 'de': 'kein Slot'},
    'slot_field_tooltip': {'en': 'Set the pan slot for this sample (Enter to apply, '
                                 'empty to release)',
                           'de': 'Pan-Slot fuer diese Probe (Enter uebernimmt, leer gibt frei)'},
    'slot_cleared': {'en': 'Slot released', 'de': 'Slot freigegeben'},
    'slot_invalid': {'en': 'Enter a number from 1 to 100', 'de': 'Zahl von 1 bis 100'},
    'slot_taken': {'en': 'Slot {slot} is taken by {owner}',
                   'de': 'Slot {slot} gehoert {owner}'},
    'to_slot_ok': {'en': 'assigned', 'de': 'zugeteilt'},
    # ── Measured column ──
    'measured_search': {'en': 'Search measured samples', 'de': 'Gemessene Proben suchen'},
    'measured_showing': {'en': 'showing last {n} of {total}',
                         'de': 'letzte {n} von {total}'},
    'measured_matches': {'en': '{n} matches', 'de': '{n} Treffer'},
    # Keys the board renders directly (kept flat so the same wording is used
    # in the header line above the measured cards).
    'showing_last': {'en': 'showing last', 'de': 'zeige letzte'},
    'of': {'en': 'of', 'de': 'von'},
    'matches': {'en': 'matches', 'de': 'Treffer'},
    'measured_empty': {'en': 'No measured samples yet.',
                       'de': 'Noch keine gemessenen Proben.'},
    'sample_id_tooltip': {'en': 'Short sample id - write it on the sample you send in',
                          'de': 'Kurze Sample-ID - auf die eingesandte Probe schreiben'},
    # ── Folders (what goes in, what comes out) ──
    'import_dir_hint': {'en': 'The app writes the generated .tprc files here. '
                              'TRIOS loads them from this folder as methods.',
                        'de': 'Die App legt die erzeugten .tprc hier ab. '
                              'TRIOS laedt sie aus diesem Ordner als Methoden.'},
    'export_dir_hint': {'en': 'TRIOS writes the measurement results here (.tri, '
                              '.xlsx, .json). The app uploads them to NOMAD and '
                              'marks the sample as measured.',
                        'de': 'TRIOS schreibt die Messergebnisse hier hinein (.tri, '
                              '.xlsx, .json). Die App laedt sie nach NOMAD und '
                              'markiert die Probe als gemessen.'},
}


# i18n: `_()` lives in ui_common (set_i18n injects STRINGS + language at page
# start); STRINGS is defined here and passed in. The module-level `_` in
# ui_common is the single translation entry point used by all UI modules.


def _load_dark_css():
    """Global dark-mode CSS (NiceGUI uses Quasar's body.body--dark, not
    Tailwind dark: variants — those never apply).

    shared=True is REQUIRED: without it the <style> is only injected into the
    current client session and can be missing on other pages/clients (the
    board cards stayed white in dark mode — verified with playwright).
    The CSS is wrapped in @layer overrides so it beats Tailwind utilities.
    Called ONCE at import time (module level) — calling it per page would
    duplicate the <style> for every client."""
    css = Path(__file__).with_name('tga_dark.css').read_text(encoding='utf-8')
    # NOT inside @layer overrides: NiceGUI declares the cascade order as
    # ... overrides, quasar_importants - so Quasar's own !important rules win
    # over anything in the overrides layer. That is why the header buttons kept
    # Quasar's blue text-primary colour no matter how specific my selector was.
    # An unlayered <style> block beats every layer, which is what a final
    # override pass needs.
    # Dark mode has to be the FIRST thing the document knows about. NiceGUI
    # ships the theme as `dark=` on the page and applies `body--dark` only after
    # the bundle has loaded and mounted - so every cold start painted the light
    # theme first and swapped a beat later (the "dark mode laedt nicht sofort"
    # report). This snippet runs in <head>, before the stylesheets paint, and
    # sets the class straight away. It reads the same config value the Python
    # side reads.
    dark_now = bool(backend.config.get('dark_mode', False))
    pre = ('<script>document.documentElement.classList.toggle('
           f'"tga-dark-boot", {str(dark_now).lower()});'
           '</script>'
           if dark_now else '')
    boot = ('<style>html.tga-dark-boot body{background:#121212;color:#e5e5e5}</style>'
            if dark_now else '')
    ui.add_head_html(f'{pre}{boot}<style>{css}</style>', shared=True)


# Load once at import time (shared -> all pages/clients, no duplication).
_load_dark_css()

# Widget references (never attach to the nicegui.ui module — it rejects
# unknown attributes). Stored in a plain dict owned by this module.
refs = {}


# ── Global search ─────────────────────────────────────────────
# One query, every view. The board rebuilds its column bodies only (so the
# input keeps the caret); the list is rebuilt, but it no longer owns an
# input of its own, so there is nothing to lose focus on.
def apply_global_search(value):
    ui_board.set_global_filter(backend, value, refs.get('board_container'))
    if 'list_container' in refs:
        build_list_body()


class _SearchController:
    """Glue between the header field and the app: index, filter, jump.

    The index is rebuilt on every query instead of being cached, because the
    upload list changes under the operator (poll timer). Building a few
    hundred entries is a list comprehension - cheaper than a stale index that
    offers a sample that is no longer there.
    """

    def search(self, query):
        try:
            index = search_index.build_index(
                _, backend.uploads,
                lambda r: i18n(backend.config,
                               backend.display_status(r['upload_id'],
                                                      r['has_result'])))
            return search_index.search(index, query)
        except Exception as exc:                         # noqa: BLE001
            # Print the traceback, not just the message: a one-line print here
            # would hide which line of the index build broke, and an empty
            # dropdown looks identical to "nothing found".
            import traceback
            print(f'[search] {type(exc).__name__}: {exc}', flush=True)
            traceback.print_exc()
            return []

    def pick(self, hit):
        """Jump to whatever was picked, then close the dropdown."""
        ui_board._close_suggestions()
        kind = hit.get('kind')
        try:
            if kind == 'sample':
                uid = str(hit['target'])
                open_detail(uid)
                # Show WHERE the result was: a card that just appears on the
                # other side of the board is easy to miss, and the operator
                # picked it from a dropdown that is now closed.
                ui.timer(0.05, lambda u=uid: _flash_card(u), once=True)
            elif kind == 'setting':
                _switch_view('tab_settings')
                # The settings panel builds its cards on first show; scrolling
                # before it exists would find nothing.
                ui.timer(0.45, lambda: _scroll_to(hit['target']), once=True)
            elif kind == 'view':
                _switch_view(hit['target'])
        except Exception as exc:                         # noqa: BLE001
            # A silent except here cost a debugging round: the NameError on the
            # tab locals was swallowed and the pick looked like it did nothing.
            import traceback
            print(f'[search.pick] {type(exc).__name__}: {exc}', flush=True)
            traceback.print_exc()


def _flash_card(uid: str):
    """Scroll the picked card into view and flash it.

    Each card carries its upload id as a class (``tga-card-uid-<id>``), which is
    what the board's drag & drop already relies on - so no extra data
    attribute is needed. The element may not be painted yet when the pick
    arrives (the board rebuilds after open_detail), hence the short retry.
    """
    # Board cards and list rows both carry the id, so one flasher serves both.
    safe = str(uid).replace("'", "")
    sel = '.tga-card-uid-' + safe + ', .tga-row-uid-' + safe
    ui.run_javascript(f"""
        (() => {{
          const sel = {sel!r};
          let tries = 0;
          const step = () => {{
            const el = document.querySelector(sel);
            if (!el) {{
              if (++tries < 10) return setTimeout(step, 80);
              return;
            }}
            let box = el.parentElement;
            while (box) {{
              const st = getComputedStyle(box);
              if (/(auto|scroll)/.test(st.overflowY)
                  && box.scrollHeight > box.clientHeight + 4) break;
              box = box.parentElement;
            }}
            const target = box || document.scrollingElement;
            if (target) {{
              const delta = el.getBoundingClientRect().top
                          - target.getBoundingClientRect().top;
              target.scrollTop = Math.max(0, target.scrollTop + delta - 90);
            }}
            el.classList.remove('tga-flash');
            void el.offsetWidth;              // restart the animation
            el.classList.add('tga-flash');
            setTimeout(() => el.classList.remove('tga-flash'), 1700);
          }};
          step();
          return true;
        }})()
    """)


def _scroll_to(anchor: str):
    """Bring a settings card into view and flash it.

    scrollIntoView() does NOT work here: the page is overflow-hidden and the
    settings live in a Quasar scroll area with its own scrolling container, so
    the browser has nothing to scroll. Walk up to the first ancestor that
    actually scrolls and move that one. The settings panel is built lazily, so
    the anchor may not exist on the first tick - retry briefly instead of
    giving up on a single attempt.
    """
    ui.run_javascript(f'''
        (() => {{
          const anchor = '.{anchor}';
          let tries = 0;
          const step = () => {{
            const el = document.querySelector(anchor);
            if (!el) {{
              if (++tries < 12) return setTimeout(step, 100);
              console.warn('[search] anchor not found:', anchor);
              return;
            }}
            // first scrollable ancestor
            let box = el.parentElement;
            while (box) {{
              const st = getComputedStyle(box);
              const scrolls = /(auto|scroll)/.test(st.overflowY)
                            && box.scrollHeight > box.clientHeight + 4;
              if (scrolls) break;
              box = box.parentElement;
            }}
            const target = box || document.scrollingElement;
            const delta = el.getBoundingClientRect().top
                        - target.getBoundingClientRect().top;
            // Assign scrollTop directly, not scrollTo(behavior:'smooth'): the
            // smooth animation is asynchronous and a second call cancels the
            // first, which left the card ~1400 px out of view. Jumping is what
            // the operator wants here anyway - the flash marks the spot.
            target.scrollTop = Math.max(0, target.scrollTop + delta - 80);
            el.classList.add('tga-flash');
            setTimeout(() => el.classList.remove('tga-flash'), 1400);
          }};
          step();
          return true;
        }})()''')

def redraw_all():
    """Rebuild board + list + detail after any state change."""
    if 'board_container' in refs:
        build_board_body()
    if 'list_container' in refs:
        build_list_body()
    if refs.get('detail_uid') is not None:
        build_detail_body(refs['detail_uid'])
    update_action_bar()


_last_paint: dict = {}


def _paint_fingerprint(rows):
    """What a redraw would actually put on screen, as a comparable value.

    The 30 s timer used to rebuild the board unconditionally. On an idle screen -
    the normal state of a lab PC - nothing had changed, so every tick tore the
    cards down and rebuilt them: visible flicker, lost drag state and a wasted
    full UI round trip. Comparing a cheap fingerprint first turns that into a
    no-op.

    Only fields the cards render go in: the upload id, its slot, and the summary
    the card prints. Deliberately not the whole row - a timestamp that changes
    without changing the picture must not trigger a redraw.
    """
    out = []
    for row in rows or []:
        summary = row.get('summary') if isinstance(row.get('summary'), dict) else {}
        out.append((
            row.get('upload_id'),
            row.get('slot'),
            row.get('status'),
            row.get('trios_name'),
            tuple(sorted((str(k), str(v)) for k, v in summary.items())),
        ))
    return tuple(out)


def redraw_if_not_searching():
    """Rebuild, but keep the typed search and its focus.

    The auto-refresh fires every 30 s. Rebuilding the board recreates the search
    field, so a rebuild that lands while someone is typing wipes the query and
    the caret - the operator types, looks away, and his search is gone. Only the
    column bodies are redrawn in that case; the search field and its counter stay
    where they are.
    """
    import ui_board
    # Cheap guard: an unchanged board is not redrawn at all. The manual refresh
    # passes its own flag because the operator asked for it and wants the
    # feedback even when nothing changed.
    # _last_paint is module state, i.e. shared by every browser client. A page
    # that was just (re)loaded has an EMPTY board, but the fingerprint from the
    # previous client still matches - so the guard skipped the redraw and the
    # new window stayed blank until the data happened to change.
    fingerprint = _paint_fingerprint(backend.uploads)
    # `force` is a one-shot: a manual refresh sets it, this call consumes it.
    # Checking it BEFORE resetting is what makes it work - and it has to be
    # read before the comparison, or a forced repaint would be skipped once and
    # land on the next tick instead.
    forced = bool(_last_paint.get('force'))
    if _last_paint.get('fp') == fingerprint and not forced:
        update_action_bar()
        return
    _last_paint['fp'] = fingerprint
    _last_paint['force'] = False
    if not ui_board.search_active():
        redraw_all()
        return
    for fn in (ui_board.refresh_open_columns,):
        try:
            fn(backend)
        except Exception as e:
            print(f'[redraw] {type(e).__name__}: {e}', flush=True)
    if refs.get('detail_uid') is not None:
        pass          # the detail panel is not being typed into; leave it stable
    update_action_bar()

# ── Refresh (io_bound so the UI never freezes) ─────────────────

def set_refresh_count(n: int) -> None:
    """Keep the refresh tooltip on the last upload count.

    The button itself no longer carries a number: next to a refresh icon a
    badge reads as "3 things to do" rather than "3 uploads". The tooltip
    keeps the detail; the board's column badges carry the counts.
    """
    tip = refs.get('refresh_tip')
    try:
        if tip is not None and n:
            tip.set_text(f'{_("refresh_now")} · {n} {_("uploads")}')
    except Exception:
        # The page may already be gone (a closed tab); a stale tooltip is harmless.
        pass


def _widget_alive(widget) -> bool:
    """True when this widget still belongs to a live browser client."""
    try:
        return widget is not None and not widget.client.is_deleted
    except Exception:                                    # noqa: BLE001
        return False


def _poll_tick():
    """The 30 s auto-refresh, but only while the page that owns it is alive.

    A reload leaves the previous client's timer running. It then rebuilt the
    board into dead elements ("client deleted"), and because the containers in
    `refs` had already been replaced by the NEW client's, the old timer was
    writing the old data into the new page - the board looked empty or stale.
    Stopping the tick as soon as its own page is gone keeps exactly one timer
    alive.
    """
    box = refs.get('board_container')
    if not _widget_alive(box):
        for t in list(refs.get('_timers', [])):
            try:
                t.deactivate()
            except Exception:                            # noqa: BLE001
                pass
        refs['_timers'] = []
        return
    # do_refresh is a COROUTINE - calling it without awaiting did nothing at all
    # (the warning "coroutine was never awaited" was in the test output for a
    # while). Hand it to the event loop instead.
    ui.timer(0.01, lambda: do_refresh(manual=False), once=True)


async def do_refresh(manual: bool = True):
    try:
        if 'sync_box' in refs:
            refs['sync_box'].clear()
            with refs['sync_box']:
                ui.spinner(size='sm')
        rows = await run.io_bound(backend.refresh)
        if 'sync_box' in refs:
            refs['sync_box'].clear()
        if rows is None:
            ui.notify('Refresh lieferte keine Daten', type='warning')
            return
        set_refresh_count(len(rows))
        # No toast on an automatic tick: every 30 s a green box saying "3 TGA
        # Uploads" is noise on a lab screen. Manual refresh keeps it.
        if manual:
            ui.notify(_('refresh_done').format(n=len(rows)), type='positive')
            # A manual refresh always repaints: the operator pressed the button
            # and expects to see something happen, even when the data is equal.
            _last_paint['force'] = True
        redraw_if_not_searching()
    except RuntimeError as e:
        # client deleted (page closed/reloaded) — timers must not crash
        if 'deleted' not in str(e):
            raise
    except Exception as e:
        # A background timer must never take the app down. The auto-refresh runs
        # every 30 s whether or not anyone is looking; one unexpected error in
        # the rebuild (a closed tab, a half-built element) used to escape as an
        # ASGI exception and left the server answering nothing at all - the page
        # froze and only a restart brought it back.
        print(f'[refresh] {type(e).__name__}: {e}', flush=True)
        try:
            ui.notify(f'Refresh failed: {e}', type='warning')
        except Exception:
            pass

# ── Open TPRC folder (DIT-288) ────────────────────────────────

def open_trios_import_dir() -> bool:
    """Open config['trios_import_dir'] in Explorer. Never raises.

    A fresh install has no folder yet, so create it (parents included) before
    opening. Any failure becomes a notification - the toolbar must not take the
    page down. Call this through open_import_folder(), which moves the blocking
    mkdir/startfile off the event loop.
    """
    path = str(backend.config.get('trios_import_dir') or '').strip()
    if not path:
        try:
            ui.notify(_('open_folder_missing'), type='warning')
        except Exception:
            pass
        return False
    try:
        folder = Path(path).expanduser()
        folder.mkdir(parents=True, exist_ok=True)
        os.startfile(str(folder))
        return True
    except Exception as e:
        try:
            ui.notify(f"{_('open_folder_failed')}{e}", type='negative')
        except Exception:
            pass
        return False


async def open_import_folder():
    """Run the Explorer call in the worker thread (os.startfile can block)."""
    await run.io_bound(open_trios_import_dir)

# ── Board ──────────────────────────────────────────────────────

def _loading_placeholder(container):
    """Spinner shown while the first refresh is still running."""
    container.clear()
    with container:
        with ui.column().classes('w-full items-center justify-center py-16 gap-2'):
            ui.spinner(size='lg').classes('text-primary')
            ui.label(_('loading_samples')).classes('text-grey-6 tga-sub')

def build_board_body():
    if not backend.uploads and backend.refreshing:
        _loading_placeholder(refs['board_container'])
        return
    try:
        ui_board.build_board(backend, refs['board_container'])
    except Exception as exc:                             # noqa: BLE001
        # A swallowed failure here left an EMPTY board with no message anywhere:
        # the columns were simply missing. Never silent again.
        import traceback
        print(f'[board] {type(exc).__name__}: {exc}', flush=True)
        traceback.print_exc()
        raise

# ── List ───────────────────────────────────────────────────────

def build_list_body():
    if not backend.uploads and backend.refreshing:
        _loading_placeholder(refs['list_container'])
        return
    ui_list.build_list(backend, refs['list_container'])

# ── Detail ─────────────────────────────────────────────────────

def build_detail_body(uid):
    ui_detail.build_detail(backend, refs['detail_container'], uid)

def open_detail(uid: str):
    refs['detail_uid'] = uid
    # A card click means the user wants to SEE the entry → open the panel
    # even if it was collapsed for a small window.
    if not refs.get('detail_open', True):
        toggle_detail(True)
    build_detail_body(uid)

# ── Action bar (contextual footer) ─────────────────────────────

def update_action_bar():
    n = len(selected)
    # Filter selection down to rows that still exist (uploads may disappear
    # after a refresh/deletion) — otherwise the footer shows a stale count
    # with all buttons disabled.
    existing = [r for r in backend.uploads if r['upload_id'] in selected]
    if len(existing) != n:
        stale = selected - {r['upload_id'] for r in backend.uploads}
        for s in stale:
            selected.discard(s)
        n = len(selected)
    if n == 0:
        refs['footer'].set_visibility(False)
        return
    refs['footer'].set_visibility(True)
    refs['footer_label'].set_text(f'{n} {_("selected")}')
    # Determine which actions apply to the selection
    rows = [r for r in backend.uploads if r['upload_id'] in selected]
    statuses = {backend.display_status(r['upload_id'], r['has_result']) for r in rows}
    all_tprc = all(r['has_tprc'] for r in rows)
    # Download .tprc: always available
    refs['btn_dl'].set_enabled(bool(rows))
    # Slots: only for received/pending (not measured)
    refs['btn_slots'].set_enabled(bool(statuses & {'pending', 'received', 'assigned'}))
    # Upload .tri: only when tprc present and not yet measured
    refs['btn_tri'].set_enabled(all_tprc and bool(statuses - {'measured'}))
    # Batch needs at least two samples: one sample is the normal single export.
    # Deliberately NOT disabled when a pan number is missing - the backend then
    # answers with the exact sample names, which tells the operator what to do.
    # A silently greyed-out button just looks broken.
    if 'btn_batch' in refs:
        refs['btn_batch'].set_enabled(len(rows) > 1)
    # Clear slot: only when something in the selection actually holds one
    if 'btn_clear_slot' in refs:
        refs['btn_clear_slot'].set_enabled(
            any(backend.slot_for(r['upload_id']) for r in rows))


def set_actions_enabled(enabled: bool):
    """Disable/enable footer action buttons (prevents double-click races)."""
    for key in ('btn_dl', 'btn_slots', 'btn_tri', 'btn_clear_slot', 'btn_batch'):
        if key in refs:
            refs[key].set_enabled(enabled)


async def action_download_tprc():
    set_actions_enabled(False)
    try:
        for uid in list(selected):
            try:
                await run.io_bound(backend.download_tprc, uid)
            except Exception as e:
                ui.notify(f'Download {uid[:8]} fehlgeschlagen: {e}', type='negative')
        ui.notify(_('downloads_done'), type='positive')
        redraw_all()
    finally:
        set_actions_enabled(True)


async def action_export_batch():
    """One .tseq for the selection - TRIOS imports it as a list of procedures."""
    set_actions_enabled(False)
    try:
        result = await run.io_bound(backend.export_batch_tseq, list(selected))
        if result.get('ok'):
            # DIT-290: no ui.download for a file that already sits in the
            # configured folder. The native save dialog has no portable start
            # directory, so a re-download would open the user profile again.
            target = Path(result['file'])
            ui.notify(_('batch_done').format(n=result['count'],
                                             name=target.name,
                                             folder=target.parent),
                      type='positive')
        else:
            ui.notify(result.get('reason') or 'Batch export failed', type='warning')
        redraw_all()
    finally:
        set_actions_enabled(True)


async def action_download_pan():
    """One .tseq for the pan, in pan order - no selection required."""
    set_actions_enabled(False)
    try:
        if not backend.pan_upload_ids():
            ui.notify(_('download_pan_no_slot'), type='warning')
            return
        result = await run.io_bound(backend.export_pan_tseq)
        if result.get('ok'):
            # Same rule as the batch button (DIT-290): the .tseq is already in
            # the configured TPRC folder, so report that folder instead of
            # offering a browser download that starts in the user profile.
            target = Path(result['file'])
            ui.notify(_('batch_done').format(n=result['count'],
                                             name=target.name,
                                             folder=target.parent),
                      type='positive')
        else:
            ui.notify(result.get('reason') or 'Pan export failed', type='warning')
        redraw_all()
    finally:
        set_actions_enabled(True)


async def action_assign_slots():
    """Hand out the crucible slots by registration date.

    With a selection that selection; without one, every sample that is waiting
    for a measurement - one button for the whole lab. The lowest free slot goes
    to the request that arrived first, because the crucible positions are
    counted in that order (the first slots are reserved for internal use).
    """
    set_actions_enabled(False)
    try:
        if selected:
            rows = [r for r in backend.uploads if r['upload_id'] in selected]
        else:
            rows = [r for r in backend.uploads
                    if backend.display_status(r['upload_id'], r['has_result'])
                    in ('pending', 'received')
                    or (backend.display_status(r['upload_id'], r['has_result']) == 'assigned'
                        and not backend.slot_for(r['upload_id']))]
        rows = [r for r in rows
                if backend.display_status(r['upload_id'], r['has_result']) != 'measured']
        # Only samples WITH a .tprc can get a slot — others would fail inside
        # save_slot_files anyway AND burn a slot number (the "3-4 statt 1-2"
        # bug). Filter here + tell the user what was skipped.
        no_tprc = [r for r in rows if not r.get('has_tprc')]
        rows = [r for r in rows if r.get('has_tprc')]
        if no_tprc:
            names = ', '.join((r.get('sample') or r['upload_id'][:8]) for r in no_tprc[:3])
            more = f' +{len(no_tprc) - 3} weitere' if len(no_tprc) > 3 else ''
            ui.notify(f'Ohne .tprc übersprungen: {names}{more}', type='warning')
        rows = by_registration(rows)
        assignments = [{'upload_id': r['upload_id'], 'sample': r['sample']} for r in rows]
        # Slots are handed out inside save_slot_files (atomic with the file
        # work — no race with the watcher assigning slots concurrently).
        ok, failed = await run.io_bound(backend.save_slot_files, assignments)
        ui.notify(f'{_("slots_assigned")}: {len(ok)}', type='positive')
        if failed:
            ui.notify(f'{len(failed)} fehlgeschlagen: {failed[0]}', type='negative')
        clear_selection()
        redraw_all()
    finally:
        set_actions_enabled(True)


async def action_upload_tri():
    set_actions_enabled(False)
    try:
        result = await ui.run.io_bound(pick_tri_file)
        if not result:
            return
        for uid in list(selected):
            try:
                await run.io_bound(backend.upload_result, uid, result)
            except Exception as e:
                ui.notify(f'Upload {uid[:8]} fehlgeschlagen: {e}', type='negative')
        ui.notify(_('result_uploaded'), type='positive')
        clear_selection()
        redraw_all()
    finally:
        set_actions_enabled(True)


def bulk_move(status: str):
    """Move every selected sample to one status (bulk action, Ctrl+A friendly)."""
    rows = [r for r in backend.uploads if r['upload_id'] in selected]
    if not rows:
        return
    if status == 'measured':
        missing = [r for r in rows if not r.get('has_result')]
        if missing:
            ui.notify(_('bulk_no_result'), type='warning')
    for r in rows:
        backend.set_status(r['upload_id'], status)
    ui.notify(f'{len(rows)} → {i18n(backend.config, status)}', type='positive')
    clear_selection()
    redraw_all()


def bulk_clear_slots():
    """Release the pan slot of every selected sample."""
    rows = [r for r in backend.uploads if r['upload_id'] in selected]
    cleared = 0
    for r in rows:
        if backend.slot_for(r['upload_id']):
            backend.clear_slot(r['upload_id'])
            cleared += 1
    ui.notify(f'{_("bulk_clear_slot_done")}: {cleared}', type='positive')
    redraw_all()


def pick_tri_file():
    """File picker via tkinter (desktop) — returns path or None."""
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk(); root.withdraw()
        path = filedialog.askopenfilename(
            title='Select .tri / .xlsx result file',
            filetypes=[('TRI/Excel files', '*.tri *.xlsx'), ('All files', '*.*')])
        root.destroy()
        return path
    except Exception:
        return None



# ── Log view ───────────────────────────────────────────────────

def build_log_body():
    if 'log_container' not in refs:
        return
    # The container can be cleared fine while the CLIENT is already gone (a
    # closed tab, a reload), and then every element built below raises
    # "Client has been deleted" - which escaped as a warning storm on the
    # 15 s watcher and made the page reload itself. Check the client first.
    try:
        client = getattr(refs['log_container'], 'client', None)
        if client is not None and getattr(client, 'is_deleted', False):
            return
        refs['log_container'].clear()
    except RuntimeError:
        return  # client deleted
    with refs['log_container']:
        for ts, tag, msg in backend.log_lines[-200:]:
            color = {'info': 'grey-7 dark:text-grey-4', 'ok': 'green-8',
                     'warn': 'orange-8', 'err': 'red-8'}.get(tag, 'grey-7 dark:text-grey-4')
            ui.label(f'[{ts}] {msg}').classes(f'text-{color.split()[0]} text-xs font-mono '
                                              f'{color.split()[1] if len(color.split())>1 else ""}')

# ── Settings tab ───────────────────────────────────────────────

def operator_sign_out():
    import operator_identity
    operator_identity.sign_out(backend.config)
    try:
        save_config(backend.config)
    except Exception:
        pass
    ui.navigate.reload()


def build_operator_gate():
    """Sign in through NOMAD - no PIN, no name list.

    The app runs on localhost and cannot read NOMAD's cookie, so it cannot know
    who is at the instrument. The TGA form runs on NOMAD's origin and can: it
    reads the cookie, learns the user, mints a token for exactly that user and
    hands it to 127.0.0.1/operator-login (see tga-forms/operator_login.py).

    A PIN was the wrong instrument for this: anyone could pick a name from a
    list, so it labelled a comment without proving anything. The NOMAD account
    does both - it identifies the person and carries the rights.
    """
    with ui.column().classes('w-full items-center justify-center p-8 gap-4') \
            .style('min-height: 70vh'):
        with ui.card().classes('w-[30rem] gap-3 p-6 items-stretch'):
            with ui.row().classes('items-center gap-2'):
                ui.icon('badge', color='primary').classes('text-2xl')
                ui.label(_('op_who')).classes('text-lg font-bold tga-title')
            ui.label(_('op_explain')).classes('text-sm text-grey-7 tga-sub')
            ui.label(_('op_login_steps')).classes('text-xs text-grey-6 tga-sub')

            ui.button(_('op_signin_nomad'), icon='login',
                      on_click=start_operator_login) \
                .props('unelevated').classes('w-full')

            current = backend.current_operator()
            if current:
                with ui.row().classes('items-center gap-2 pt-2'):
                    ui.icon('check_circle').classes('text-green-7 text-base')
                    ui.label(_('op_current_name').format(name=current)) \
                        .classes('text-xs text-grey-6')

    # DIT-282: the sign-in happens in a browser tab, so a page that is already
    # on screen has to notice it by itself. Poll the ONE "pick up the login"
    # function; it compares the config file's mtime first, so this 1 Hz timer
    # does not re-read the file unless the sign-in actually wrote something.
    def _login_arrived():
        if not backend.pick_up_operator_login():
            return
        timer.cancel()
        content = ui.context.client.content
        content.clear()                 # drop the gate
        with content:
            build_board_shell()         # same renderer as the first page build
        ui.notify(_('op_welcome').format(name=backend.current_operator()),
                  type='positive')

    timer = ui.timer(1.0, _login_arrived)


def operator_login_url() -> str:
    """Where the browser has to go: the form page that mints the token."""
    base = (backend.config.get('operator_login_base')
            or 'https://researchdata.e-conversion.de/nomad-oasis/api/tga-forms')
    port = os.environ.get('TGA_PORT', '8080')
    return f'{base.rstrip("/")}/operator-login?port={port}'


def start_operator_login():
    """Open the sign-in page in the default browser."""
    url = operator_login_url()
    try:
        webbrowser.open(url)
    except Exception:
        pass
    ui.notify(_('op_browser_hint').format(url=url), type='info', timeout=12000)


def apply_operator_login(fragment: str) -> dict:
    """Take the token from the fragment, verify it against NOMAD, keep it.

    Verification matters: the redirect can be triggered by anyone, so the token
    is only accepted if NOMAD answers for it - and the displayed name comes from
    NOMAD, never from the fragment.
    """
    import urllib.parse as _up
    data = dict(_up.parse_qsl(fragment or ''))
    raw = (data.get('token') or '').strip()
    if not raw.startswith('nomad_pat_'):
        return {'ok': False, 'reason': _('op_bad_token')}
    url = backend.config.get('nomad_url', '')
    try:
        client = NomadClient(url, raw, verify=backend.config.get('verify_ssl', False))
        client.list_uploads(per_page=1)
    except NomadApiError as e:
        return {'ok': False, 'reason': _('op_token_rejected').format(err=str(e))}
    except Exception as e:
        return {'ok': False, 'reason': str(e)}
    name = (data.get('name') or '').strip() or 'operator'
    backend.config['nomad_pat'] = raw
    from datetime import datetime
    backend.config['operator_account'] = {
        'name': name,
        'since': datetime.now().isoformat(timespec='seconds')}
    try:
        save_config(backend.config)
    except Exception:
        pass
    backend.client = client
    backend.log(f'Operator signed in through NOMAD: {name}', 'ok')
    return {'ok': True, 'name': name}


_LOGIN_ROUTE_BUILT = False


def _build_operator_login_landing():
    """The page the browser lands on after signing in: 127.0.0.1/operator-login.

    Plain HTML plus one fetch, deliberately NOT a NiceGUI page. The token sits in
    the URL fragment, so it has to be read by JavaScript in the browser and
    POSTed back; a NiceGUI page would need a websocket round-trip for that, and
    in testing the timer firing before the socket was up produced "not a valid
    token" on a perfectly good token. A static page has no such ordering.

    The token is removed from the address bar first, so it does not stay in the
    history, and it never appears in a URL again.
    """
    global _LOGIN_ROUTE_BUILT
    if _LOGIN_ROUTE_BUILT:
        return
    _LOGIN_ROUTE_BUILT = True

    page = """<!doctype html>
<html><head><meta charset="utf-8"><title>TGA Operator</title>
<style>
 body {font-family:system-ui,sans-serif;background:#0d2a3a;color:#e8eef1;
       display:flex;align-items:center;justify-content:center;height:100vh;margin:0}
 .box {background:#12384d;padding:2rem 2.5rem;border-radius:14px;max-width:32rem;
       line-height:1.55}
 .err {color:#ff9d8a} .ok {color:#8ce99a}
</style></head>
<body><div class="box">
 <h2 id="head">Taking over the sign-in…</h2>
 <p id="msg" class="err"></p>
</div>
<script>
 (async function () {
   var head = document.getElementById('head');
   var msg  = document.getElementById('msg');
   var frag = location.hash.slice(1);
   // Clear the address bar before anything else: the token must not stay in the
   // history or be copied out of a visible URL.
   history.replaceState(null, '', location.pathname);
   if (!frag) {
     head.textContent = 'Nothing to sign in';
     msg.textContent = 'Open this page from the operator app.';
     return;
   }
   try {
     var r = await fetch('/api/operator-login', {
       method: 'POST',
       headers: {'Content-Type': 'application/json'},
       body: JSON.stringify({fragment: frag})
     });
     var d = await r.json();
     if (d.ok) {
       head.className = 'ok';
       head.textContent = 'Signed in as ' + d.name;
       msg.className = '';
       msg.textContent = 'The operator app is switching to the board…';
       // The app window polls for this sign-in and rebuilds itself; this tab
       // only has to get out of the way (DIT-282).
       setTimeout(function () {
         window.close();
         // window.close() is ignored for a tab that was not opened by script
         // (which is the normal case here). Never leave a dead end.
         setTimeout(function () {
           head.textContent = 'Signed in as ' + d.name;
           msg.className = '';
           msg.textContent = 'You can close this tab. The operator app already '
                             + 'shows the board.';
         }, 400);
       }, 1200);
     } else {
       head.textContent = 'Sign-in failed';
       msg.textContent = d.reason || 'unknown error';
     }
   } catch (e) {
     head.textContent = 'Sign-in failed';
     msg.textContent = String(e);
   }
 })();
</script></body></html>"""

    from nicegui import app as _app
    from fastapi import Request as _Request
    from fastapi.responses import HTMLResponse, JSONResponse

    @_app.post('/api/operator-login')
    async def operator_login_api(request: _Request):
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({'ok': False, 'reason': 'malformed request'})
        result = apply_operator_login(str((body or {}).get('fragment') or ''))
        return JSONResponse(result)

    @ui.page('/operator-login')
    def operator_login_landing():
        # A raw HTML page: no Vue, no websocket, nothing that can arrive late.
        return HTMLResponse(page)


def build_settings():
    cfg = backend.config
    # The page itself is overflow-hidden (see index()), so a tall settings
    # list needs its own scroll area or it becomes unreachable on small
    # windows. It fills the view (flex-1) instead of a fixed
    # calc(100vh-220px): that guess was 118 px more than header and padding
    # take, which left an empty band under the settings and ended the
    # scrollbar above it. The pane row has the window's height since the
    # detail-panel scroll fix, so the remaining height is simply what is left.
    with ui.scroll_area().classes('w-full flex-1 min-h-0'):
        with ui.column().classes('gap-4 p-4 w-full max-w-2xl'):
            with ui.card().classes('w-full gap-3 p-4 tga-set-appearance'):
                ui.label(_('appearance_lang')).classes('font-bold tga-title')
                with ui.row().classes('items-center gap-4'):
                    ui.select({'en': 'English', 'de': 'Deutsch'}, value=cfg.get('language', 'en'),
                              label=_('language')).classes('w-40') \
                        .on_value_change(change_language)
                    # Dark mode lives in the config (persisted), applied globally.
                    # The dark_mode element is created here (settings is the only
                    # place the toggle exists now).
                    refs['dark_mode_el'] = ui.dark_mode(
                        value=backend.config.get('dark_mode', False))
                    ui.switch(_('dark_mode'), value=cfg.get('dark_mode', False)) \
                        .props('color=primary') \
                        .on_value_change(lambda e: set_dark_mode(bool(e.value)))
            with ui.card().classes('w-full gap-3 p-4 tga-set-instrument'):
                ui.label(_('instrument')).classes('font-bold tga-title')
                # Pan-Groesse: Board und save_slot_files lesen num_pans aus der
                # Config; nach der Aenderung neu zeichnen (x/NUM_SLOTS).
                with ui.row().classes('items-center gap-3 w-full'):
                    pan_in = ui.number(_('pan_positions'), value=pan_positions(),
                                       min=1, max=100, precision=0, step=1) \
                        .classes('w-40')
                    ui.label(_('pan_positions_hint')).classes('text-xs text-grey-6 tga-sub')
                pan_in.on_value_change(lambda e: set_num_pans(e.value))
                with ui.row().classes('items-center gap-3 w-full'):
                    internal_in = ui.number(_('external_slots'),
                                            value=internal_slots(backend.config),
                                            min=0, max=50, precision=0, step=1).classes('w-40')
                    ui.label(_('external_slots_hint')).classes('text-xs text-grey-6 tga-sub')
                # The visible concept is "internal"; the config key keeps its
                # old name so an installed app's value is still read.
                internal_in.on_value_change(lambda e: save_setting(
                    'external_slots', int(e.value or 0)))
                gas_in = ui.select(['N2', 'Air'], value=cfg.get('gas_default', 'N2'),
                                   label=_('default_gas')).classes('w-40')
                ui.label(_('default_gas_hint')).classes('text-xs text-grey-6 tga-sub')
                with ui.row().classes('items-center gap-3'):
                    flow_in = ui.number(_('sample_flow'), value=float(cfg.get('sample_flow', 200.0)),
                                        min=0, max=1000, precision=1, step=10).classes('w-40')
                    bal_in = ui.number(_('balance_flow'), value=float(cfg.get('balance_flow', 80.0)),
                                       min=0, max=1000, precision=1, step=10).classes('w-40')
                    res_in = ui.number(_('reserve_flow'), value=float(cfg.get('reserve_flow', 40.0)),
                                       min=0, max=1000, precision=1, step=10).classes('w-40')
                flow_in.on_value_change(lambda e: save_flows(sample=e.value))
                bal_in.on_value_change(lambda e: save_flows(balance=e.value))
                res_in.on_value_change(lambda e: save_flows(reserve=e.value))
                ui.label(_('flows_hint')).classes('text-xs text-grey-6 tga-sub')
                # Measured-Spalte: nur der Config-Key, die Liste filtert weiter
                # der Board-Aufbau (measured_last_n).
                meas_in = ui.number(_('measured_shown'), value=int(measured_last_n()),
                                    min=5, max=200, precision=0, step=5).classes('w-40')
                meas_in.on_value_change(lambda e: save_setting(
                    'measured_last_n', int(e.value or 25)))
                ui.label(_('measured_shown_hint')).classes('text-xs text-grey-6 tga-sub')

                def _gas_changed(e, _flow=flow_in, _bal=bal_in):
                    # Gaswechsel laedt das Profil des neuen Gases in die Felder
                    # und speichert es. Ein manuell geaenderter Fluss wird
                    # gespeichert und beim naechsten Start wieder geladen.
                    gas = str(e.value or 'N2')
                    cfg['gas_default'] = gas
                    f = backend.default_flows(gas)
                    cfg['sample_flow'], cfg['balance_flow'] = f['sample'], f['balance']
                    _flow.value = f['sample']
                    _bal.value = f['balance']
                    save_setting('gas_default', gas)

                gas_in.on_value_change(_gas_changed)
            with ui.card().classes('w-full gap-3 p-4 tga-set-nomad'):
                ui.label(_('nomad_conn')).classes('font-bold tga-title')
                url_in = ui.input(_('nomad_url'), value=cfg.get('nomad_url', '')).classes('w-full')
                pat_in = ui.input(_('api_token'), value=cfg.get('nomad_pat', '')) \
                    .props('type=password').classes('w-full') \
                    .tooltip('NOMAD PAT mit uploads:read/write, entries:read + uploads:process')
            with ui.card().classes('w-full gap-3 p-4 tga-set-advanced'):
                # ALLE frueheren versteckten Schalter in einer Card "Advanced",
                # je Schalter eine Zeile Klartext (der Operator liest die Zeile).
                # Genau die Keys aus DEFAULT_CONFIG - nichts doppelt.
                ui.label(_('advanced')).classes('font-bold tga-title')
                for key, label_key, hint_key, color in ADVANCED_SWITCHES:
                    ui.switch(_(label_key), value=bool(cfg.get(key, DEFAULT_CONFIG[key]))) \
                        .props(f'color={color}') \
                        .on_value_change(lambda e, k=key: save_setting(k, bool(e.value)))
                    ui.label(_(hint_key)).classes('text-xs text-grey-6 tga-sub')
            with ui.card().classes('w-full gap-3 p-4 tga-set-trios'):
                ui.label(_('trios_dirs')).classes('font-bold tga-title')
                # Two folders, two different jobs. The names alone were not
                # enough (DIT-202): the operator has to know which one TRIOS
                # loads methods from and which one it writes results into.
                with ui.row().classes('items-center gap-1 w-full'):
                    imp_in = ui.input(_('import_dir'),
                                      value=cfg.get('trios_import_dir', '')).classes('flex-1')
                    ui_board.build_open_folder_button(
                        open_import_folder,
                        classes='tga-open-folder-settings-btn')
                    ui.icon('info').classes('text-grey-6').tooltip(_('import_dir_hint'))
                ui.label(_('import_dir_hint')).classes('text-xs text-grey-6 tga-sub')
                with ui.row().classes('items-center gap-1 w-full'):
                    exp_in = ui.input(_('export_dir'),
                                      value=cfg.get('trios_export_dir', '')).classes('flex-1')
                    ui.icon('info').classes('text-grey-6').tooltip(_('export_dir_hint'))
                ui.label(_('export_dir_hint')).classes('text-xs text-grey-6 tga-sub')
                ui.input(_('poll_interval'), value=str(cfg.get('poll_interval', 15))) \
                    .classes('w-40').on_value_change(
                        lambda e: save_setting('poll_interval', int(e.value or 15)))
            with ui.card().classes('w-full gap-3 p-4 tga-set-operator'):
                ui.label(_('op_manage')).classes('font-bold tga-title')
                # No roster, no PIN: the account is the identity. This panel shows
                # who is signed in and offers the two ways out (switch = sign out
                # and sign in again, or sign out on a shared machine).
                import operator_identity
                acc = operator_identity.account(cfg)
                if acc:
                    with ui.row().classes('items-center gap-2 w-full'):
                        ui.icon('verified_user').classes('text-green-7 text-base')
                        ui.label(acc['name']).classes('text-sm flex-1 tga-title font-bold')
                        ui.badge(_('op_current')).props('color=primary outline') \
                            .classes('text-xs')
                    if acc.get('since'):
                        ui.label(f"{_('op_since')}: {acc['since'][:16].replace('T', ' ')}") \
                            .classes('text-xs text-grey-6')
                    with ui.row().classes('gap-2'):
                        ui.button(_('op_signin_nomad'), icon='sync',
                                  on_click=start_operator_login).props('outline dense')
                        ui.button(_('op_signout'), icon='logout',
                                  on_click=operator_sign_out).props('outline dense')
                else:
                    ui.label(_('op_not_signed_in')).classes('text-sm text-grey-6')
                    ui.button(_('op_signin_nomad'), icon='login',
                              on_click=start_operator_login) \
                        .props('unelevated dense').classes('self-start')
                ui.label(_('op_account_hint')).classes('text-xs text-grey-6 tga-sub')
            with ui.card().classes('w-full gap-3 p-4 tga-set-updates'):
                ui.label(_('updates')).classes('font-bold tga-title')
                with ui.row().classes('items-center gap-3'):
                    ui.button(_('update_now'), on_click=lambda: check_updates(True)) \
                        .props('outline icon=system_update')
                    ui.label(f'v{APP_VERSION}').classes('text-xs font-mono')
            with ui.row().classes('gap-2'):
                ui.button(_('save'), on_click=lambda: save_settings(
                    url_in, pat_in, imp_in, exp_in)).props('color=primary')
                ui.button(_('connect_load'),
                          on_click=do_refresh).props('icon=cloud_done outline')


# Alle Advanced-Schalter: (Config-Key, Label-Key, Klartext-Key, Farbe).
# Genau die Keys aus DEFAULT_CONFIG, die frueher versteckt/verstreut waren -
# keine Doppelungen, nichts vergessen.
ADVANCED_SWITCHES = (
    ('verify_ssl', 'ssl_verify', 'ssl_verify_hint', 'primary'),
    ('auto_download', 'auto_dl', 'auto_dl_hint', 'primary'),
    ('auto_upload', 'auto_up', 'auto_up_hint', 'primary'),
    ('auto_mark_measured', 'auto_measured', 'auto_measured_hint', 'primary'),
    ('debug_mode', 'debug_mode', 'debug_hint', 'amber'),
    ('update_on_start', 'update_check', 'update_check_hint', 'primary'),
)


def pan_positions() -> int:
    """Anzahl der Pan-Positionen (Settings, Fallback ui_common.NUM_SLOTS)."""
    from ui_common import NUM_SLOTS
    try:
        return int(backend.config.get('num_pans', NUM_SLOTS))
    except (TypeError, ValueError):
        return NUM_SLOTS


def measured_last_n() -> int:
    """Wie viele gemessene Einträge die Measured-Spalte zeigt."""
    try:
        n = int(backend.config.get('measured_last_n', 25))
    except (TypeError, ValueError):
        n = 25
    return max(5, min(200, n))


def save_setting(key, value):
    """Einen einzelnen Settings-Wert setzen und sofort persistieren."""
    backend.config[key] = value
    try:
        save_config(backend.config)
    except Exception as e:
        ui.notify(f"{_('save_failed')}{e}", type='negative')
        return
    ui.notify(_('saved'), type='positive')


def set_num_pans(value):
    """Pan-Groesse speichern + Board/Liste neu zeichnen (x/NUM_SLOTS)."""
    try:
        n = int(value or 30)
    except (TypeError, ValueError):
        n = 30
    n = max(1, min(100, n))
    save_setting('num_pans', n)
    redraw_all()


def save_flows(sample=None, balance=None, reserve=None):
    """Sample-/Balance-/Reserve-Fluss aus den Settings speichern (mL/min).

    Der Wert landet im Profil des Default-Gases (die eine Quelle) und im
    Settings-Feld; ein neuer Sample-Auftrag bekommt ihn als Default.
    """
    try:
        backend.set_default_flows(sample=sample, balance=balance, reserve=reserve)
    except Exception as e:
        ui.notify(f"{_('save_failed')}{e}", type='negative')
        return
    ui.notify(_('saved'), type='positive')


def change_language(e):
    """Persist language + rebuild the whole page with the new strings."""
    backend.config['language'] = e.value
    try:
        save_config(backend.config)
    except Exception:
        pass
    # The reload rebuilds the page and empties the search INPUT, but the query
    # lives in ui_board._global_filter (module state, survives the reload). That
    # mismatch is the reported bug: an empty field while the board kept
    # filtering. Clear it before reloading so field and state agree.
    ui_board.clear_global_filter(backend)
    ui.navigate.reload()

def set_dark_mode(value: bool):
    """Apply + persist dark mode (config is the single source of truth)."""
    backend.config['dark_mode'] = bool(value)
    try:
        save_config(backend.config)
    except Exception as e:
        ui.notify(f'Dark mode speichern fehlgeschlagen: {e}', type='negative')
    # The page-level dark_mode element toggles the actual theme.
    if 'dark_mode_el' in refs:
        refs['dark_mode_el'].toggle() if value != refs['dark_mode_el'].value else None


def save_settings(url_in, pat_in, imp_in, exp_in):
    cfg = backend.config
    cfg['nomad_url'] = url_in.value.strip()
    if pat_in.value.strip():
        cfg['nomad_pat'] = pat_in.value.strip()  # only overwrite if non-empty
    cfg['trios_import_dir'] = imp_in.value.strip()
    cfg['trios_export_dir'] = exp_in.value.strip()
    try:
        save_config(cfg)
        ui.notify(_('saved'), type='positive')
        connect()
    except Exception as e:
        ui.notify(f"{_('save_failed')}{e}", type='negative')


# ── Main page ──────────────────────────────────────────────────

def _neutralise_header_buttons():
    """Make the header buttons use the row's neutral colour.

    Quasar binds the primary colour inline (no CSS class involved), so CSS
    cannot override it. Removing the inline colour and the text-primary class
    hands the colour back to our stylesheet - that is what makes the right-hand
    buttons look like the tabs instead of standing out in blue.
    """
    ui.run_javascript('''
        (() => {
          document.querySelectorAll('.tga-topbar .q-btn').forEach(btn => {
            btn.classList.remove('text-primary');
            btn.style.removeProperty('color');
            btn.querySelectorAll('*').forEach(k => k.style.removeProperty('color'));
          });
        })()
    ''')


def toggle_detail(open_state=None):
    """Show/hide the right-hand detail panel (small screens: more space
    for board/list/settings). Cards auto-open it via open_detail()."""
    if open_state is None:
        refs['detail_open'] = not refs.get('detail_open', True)
    else:
        refs['detail_open'] = bool(open_state)
    refs['detail_col'].set_visibility(refs['detail_open'])


async def _auto_fit_detail():
    """Small window → collapse the detail panel so all tabs + content fit.
    The user can still open it per card-click or the toolbar button."""
    try:
        w = await ui.context.client.run_javascript('window.innerWidth')
        if isinstance(w, (int, float)) and w < 1150:
            toggle_detail(False)
    except Exception:
        pass


# ── Self-update ────────────────────────────────────────────────
# The EXE updates itself: a feed in the deployment names version, sha256 and
# the GitHub release asset; the swap script waits for this process to exit.
# Nothing installs without a matching sha256, and nothing installs while the
# operator has not confirmed.


def _update_url():
    return backend.config.get('update_url') or updater.DEFAULT_FEED


def build_update_banner(info):
    """Toolbar badge for a newer release (built once per page)."""
    box = refs.get('update_box')
    if box is None:
        return
    box.clear()
    with box:
        btn = ui.button(_('update_avail'), on_click=lambda: open_update_dialog(info)) \
            .props('color=amber unelevated dense icon=system_update')
        ui.label(f"v{info.get('version', '?')}").classes('text-xs font-mono tga-title')
        if info.get('notes'):
            btn.tooltip(info['notes'])


async def check_updates(manual=False):
    if not manual and not backend.config.get('update_on_start', True):
        return
    url = _update_url()
    try:
        info = await run.io_bound(lambda: updater.check(url))
    except Exception as e:  # never let an update check break the board
        info = None
        if manual:
            ui.notify(f'Update check failed: {e}', type='negative')
    if not info:
        if manual:
            ui.notify(_('update_none'), type='info')
        return
    build_update_banner(info)
    if manual:
        ui.notify(f"{_('update_avail')} v{info['version']}", type='warning')


def open_update_dialog(info):
    async def install():
        dlg.close()
        ui.notify('Download…', type='info')
        try:
            path = await run.io_bound(lambda: updater.download(info))
        except Exception as e:
            ui.notify(f'Download failed: {e}', type='negative')
            return
        target = updater.frozen_exe()
        if not target:
            ui.notify(f"{_('update_dev')}: {path.name}", type='warning')
            return
        try:
            await run.io_bound(lambda: updater.install(path, target))
        except Exception as e:
            ui.notify(f'Install failed: {e}', type='negative')
            return
        ui.notify('Restarting…', type='positive')
        ui.timer(1.2, lambda: os._exit(0), once=True)

    with ui.dialog() as dlg, ui.card().classes('w-[30rem] gap-3'):
        ui.label(f"{_('update_avail')} v{info.get('version', '?')}") \
            .classes('text-lg font-bold')
        if info.get('notes'):
            ui.label(info['notes']).classes('text-sm whitespace-pre-line')
        ui.label(_('update_note')).classes('text-xs text-grey-7')
        with ui.row().classes('w-full justify-end gap-2'):
            if info.get('page'):
                ui.button(_('update_open'),
                          on_click=lambda: ui.navigate.to(info['page'], new_tab=True)) \
                    .props('flat')
            ui.button(_('cancel'), on_click=dlg.close).props('flat')
            ui.button(_('update_install'), on_click=install).props('color=primary')
    dlg.open()


class _ViewBox:
    """One view's container, with the ``value`` API the old tab panel had."""

    def __init__(self, key: str, box):
        self.key = key
        self.box = box

    @property
    def value(self):
        return self.key if self.is_visible() else None

    @value.setter
    def value(self, key):
        self.show(key == self.key)

    def is_visible(self) -> bool:
        try:
            return bool(self.box.visible)
        except Exception:                                # noqa: BLE001
            return True

    def show(self, on: bool):
        try:
            self.box.set_visibility(bool(on))
        except Exception as exc:                         # noqa: BLE001
            print(f'[view] {type(exc).__name__}: {exc}', flush=True)


class _Nav:
    """The four views as a tiny object with the API the tabs had.

    The views used to be a Quasar tab strip. Quasar controls the gap inside
    ``.q-tabs__content`` (a 1 px flex gap that no selector would let me change
    reliably), so the left group could never be spaced like the right one - the
    two sides measured 80/66/94/67 px tiles on one side and 121/34/95 on the
    other. They are plain buttons now, built by the same helper as Refresh and
    Sign out, and this object keeps the call sites unchanged (``set_value`` is
    what the search uses to jump).
    """

    def __init__(self):
        self.buttons: dict = {}
        self.value = 'tab_board'

    def add(self, key: str, button, on_pick):
        self.buttons[key] = (button, on_pick)

    def set_value(self, key: str):
        """Switch to a view, exactly like clicking its button."""
        key = str(key)
        for k, (btn, pick) in self.buttons.items():
            btn.classes(add='tga-tab--active' if k == key else '',
                        remove='' if k == key else 'tga-tab--active')
        hit = self.buttons.get(key)
        if hit:
            self.value = key
            hit[1]()


def _build_nav() -> _Nav:
    """Four view buttons, built from the same helper as the action buttons."""
    nav = _Nav()
    views = (
        ('tab_board', 'view_kanban'),
        ('tab_list', 'view_list'),
        ('tab_settings', 'settings'),
        ('tab_log', 'terminal'),
    )
    for key, icon in views:
        btn = ui.button(_(_NAV_KEYS[key]), icon=icon,
                        on_click=lambda k=key: _switch_view(k)) \
            .props('flat dense no-caps') \
            .classes('tga-nav-btn' + (' tga-tab--active' if key == nav.value else ''))
        btn.classes(remove='text-primary')
        nav.add(key, btn, lambda k=key: _switch_view(k, redraw=True))
    return nav


_NAV_KEYS = {'tab_board': 'tab_board', 'tab_list': 'tab_list',
             'tab_settings': 'tab_settings', 'tab_log': 'tab_log'}
_VIEW_PANEL: dict = {}


def _switch_view(key: str, redraw: bool = False):
    """Show exactly one view.

    Every box is toggled explicitly instead of asking the target box to hide
    the others: set_visibility only affects the box you call it on, so the
    old version left Settings and Log on screen together - and never hid the
    board at all, because the board is the box that starts visible.
    """
    # refs belongs to THIS client; _VIEW_PANEL is module state, so a second
    # window would toggle the first window's boxes and nothing would happen.
    boxes = refs.get('_view_boxes') or _VIEW_PANEL
    for k, box in boxes.items():
        box.show(k == key)
    nav = refs.get('tabs')
    if nav is not None:
        for k, (btn, _pick) in nav.buttons.items():
            btn.classes(add='tga-tab--active' if k == key else '',
                        remove='' if k == key else 'tga-tab--active')
        nav.value = key
    # Board and list are rebuilt on demand; settings and log render once.
    if redraw and key in ('tab_board', 'tab_list'):
        try:
            redraw_all()
        except Exception:                            # noqa: BLE001
            pass

@ui.page('/')
def index():
    from ui_common import set_i18n
    set_i18n(STRINGS, backend.config.get('language', 'en'))
    # Detail panel starts COLLAPSED — it opens on card click (open_detail)
    # or via the toolbar chevron. An open-but-empty panel at startup just
    # wastes half the window ("warum öffnet es mit der detailsicht
    # eingeblendet aber ohne etwas ausgewählt?").
    refs.setdefault('detail_open', False)
    # DIT-296: no title band. The window title already names the app, so the
    # blue header is gone; the operator line and the controls now live in the
    # tab toolbar below so no empty strip is left above the board.

    # ── Operator sign-in gate (DIT-209) ──
    # The PC runs under one shared TUM account, so the app has to ask who is
    # actually standing at the instrument. Not a security boundary - an audit
    # trail. It sits before the board so nothing is assigned or uploaded
    # anonymously.
    # DIT-282: the sign-in writes the account in a browser tab (i.e. into the
    # config FILE). A page that is already open keeps its old in-memory copy,
    # so pick the login up from disk before deciding what to render. The gate's
    # own 1 Hz timer calls the same function, which is what makes a running app
    # switch to the board without a restart.
    backend.pick_up_operator_login()
    if not backend.current_operator():
        build_operator_gate()
        return
    build_board_shell()


def build_board_shell():
    """Render the board shell: tabs, detail panel, footer and the timers.

    DIT-282: one renderer for the first page build and for the rebuild after a
    NOMAD sign-in arrives at the gate. Keeping it in a single function means the
    board markup cannot drift between the two paths.
    """

    with ui.row().classes('tga-topbar w-full flex-nowrap'):
        # Who is working: the audit trail starts here, so it stays
        # visible. A long name truncates instead of pushing the
        # controls off the row.
        with ui.row().classes('tga-who flex-none'):
            ui.element('div').classes('tga-who-dot')
            ui.label(str(backend.current_operator() or '')).classes(
                'tga-who-name tga-title truncate max-w-[14rem]')
        # One search for the whole app: board, list and the measured
        # column all read this query. The list used to carry a second
        # field of its own, which meant two filters with different
        # scopes and no way to tell which one was active.
        search_ctl = _SearchController()
        refs['search_global'] = ui_board.build_global_search(
            lambda value: apply_global_search(value), search_ctl)
        # The actions sit right-aligned as one group of equal buttons;
        # the spacer before them is what puts them on the edge.
        ui.element('div').classes('flex-1')
        with ui.row().classes('tga-actions flex-none'):
            # Navigation sits in the SAME group as the actions: one surface,
            # one gap, one tile size. Built by the same helper, so a future
            # padding change cannot drift between the two sides again.
            refs['tabs'] = _build_nav()
            _sep = ui.element('div').classes('tga-sep')
            # Update + sync indicators used to live in the title band;
            # they stay in the toolbar so the banner still appears.
            refs['update_box'] = ui.row().classes('items-center gap-2')
            refs['sync_box'] = ui.row().classes('items-center gap-2')
            refs['btn_refresh'], refs['refresh_tip'] = \
                ui_board.build_refresh_button(
                    lambda: do_refresh(manual=True), len(backend.uploads))
            # Quasar puts text-primary (blue) on these buttons. A CSS
            # override kept losing to Quasar's own !important layer, so
            # the class is removed at the source - one colour for the
            # whole row without a specificity fight.
            refs['btn_refresh'].classes(remove='text-primary')
            # DIT-288: open the folder the app downloads .tprc/.tseq into.
            ui_board.build_open_folder_button(open_import_folder)
            # DIT-295: sign-out belongs with the other toolbar controls.
            refs['btn_signout'] = ui.button(
                _('op_signout'), icon='logout',
                on_click=operator_sign_out) \
                .props('flat dense no-caps') \
                .classes('tga-signout-btn') \
                .tooltip(_('op_signout'))
            refs['btn_signout'].classes(remove='text-primary')
    # Two panes side by side: the tab content on the left, the detail
    # panel on the right. The header above is OUTSIDE this row, so the
    # panel starts at the top of the pane area - not level with the
    # toolbar it used to run into.
    # flex-nowrap: Quasar's .row wraps by default, and in a wrapping row each
    # item is as tall as its content, not as tall as the row - the detail
    # panel then outgrew the window and could not scroll (check_detail_scroll).
    with ui.row().classes('tga-panes w-full flex-1 flex-nowrap items-stretch min-h-0'):
        with ui.column().classes('flex-1 min-w-0 min-h-0'):
            # Four views, all built once and kept in the DOM; switching is a
            # visibility flip, which is why it is instant. They used to be
            # Quasar tab panels, which brought the tab strip's own layout with
            # them.
            with ui.element('div').classes('tga-views w-full flex-1 min-h-0'):
                refs['_view_boxes'] = {}
                for key in ('tab_board', 'tab_list', 'tab_settings', 'tab_log'):
                    box = ui.column().classes('tga-view w-full gap-0')
                    if key == 'tab_settings':
                        # Settings fills the pane: its scroll area takes the
                        # height that is left (see build_settings).
                        box.classes('flex-1 min-h-0')
                    if key != 'tab_board':
                        box.set_visibility(False)
                    _VIEW_PANEL[key] = _ViewBox(key, box)
                    refs['_view_boxes'][key] = _VIEW_PANEL[key]
                    with box:
                        if key == 'tab_board':
                            refs['board_container'] = ui.column().classes('w-full')
                        elif key == 'tab_list':
                            refs['list_container'] = ui.column().classes('w-full')
                        elif key == 'tab_settings':
                            build_settings()
                        else:
                            refs['log_container'] = ui.column().classes('w-full gap-0 p-2')

        # Detail panel: fixed right column (collapsible — see toggle_detail)
        with ui.column().classes('tga-detail w-80 min-w-80 border-l border-grey-3 min-h-0 overflow-y-auto') as detail_col:
            refs['detail_col'] = detail_col
            refs['detail_container'] = ui.column().classes('w-full min-h-0')
    # Quasar/Vue writes the primary colour INLINE on these buttons (no
    # stylesheet class, so no CSS selector can win against it - verified: no
    # 'text-primary' rule exists in any sheet, the value comes from Vue's
    # binding). The only reliable fix is to strip the inline colour and the
    # class from the DOM once the row exists.
    ui.timer(0.6, _neutralise_header_buttons, once=True)

    # Update check runs once, after the page is up (off the UI thread).
    ui.timer(2.0, lambda: check_updates(False), once=True)

    # Apply the startup state: panel collapsed until a card is clicked.
    if not refs.get('detail_open', False):
        refs['detail_col'].set_visibility(False)

    # Action bar (footer, hidden until selection)
    with ui.footer() as footer:
        with ui.row().classes('items-center justify-between px-4 py-2 w-full'):
            with ui.row().classes('items-center gap-3'):
                refs['footer_label'] = ui.label(f'0 {_("selected")}').classes('text-sm font-bold')
                refs['btn_dl'] = ui.button(_('dl_tprc'), on_click=action_download_tprc)
                refs['btn_slots'] = ui.button(_('assign_slots'), on_click=action_assign_slots)
                refs['btn_tri'] = ui.button(_('up_tri'), on_click=action_upload_tri)
                # Batch: one .tseq for the whole selection, for TRIOS's batch import.
                refs['btn_batch'] = ui.button(
                    _('batch_tseq'), icon='playlist_add',
                    on_click=action_export_batch).props('outline')
                # Bulk actions: move the whole selection to another status, or
                # release the pan slots it holds. Both work on what is selected
                # (Ctrl+A fills that selection with the visible column).
                with ui.button(_('bulk_move'), icon='drive_file_move').props('outline'):
                    with ui.menu():
                        for st in STATUSES:
                            ui.menu_item(i18n(backend.config, st),
                                         lambda s=st: bulk_move(s))
                refs['btn_clear_slot'] = ui.button(
                    _('bulk_clear_slot'), icon='pan_tool_alt',
                    on_click=bulk_clear_slots).props('outline')
            ui.button('', on_click=lambda: (clear_selection(), update_action_bar()))\
                .props('icon=close flat round dense')
    refs['footer'] = footer
    footer.set_visibility(False)

    # Keyboard: Ctrl+A selects every visible card of the active column, Esc
    # clears the selection. ui.keyboard listens on the page, but a focused
    # input must keep its own Ctrl+A (selecting text), so the handler checks
    # the active element first.
    def on_key(e):
        if not e.action.keydown:
            return
        # A focused text field keeps its own Ctrl+A (selecting text there);
        # check the active element before stealing the keystroke.
        tag = ''
        try:
            tag = ui.run_javascript(
                "(() => { const a=document.activeElement; if(!a) return ''; "
                "const t=(a.tagName||'').toUpperCase(); "
                "const ty=(a.type||'').toLowerCase(); "
                "return (t==='TEXTAREA' || t==='INPUT') ? 'field' : 'page'; })()") or ''
        except Exception:
            tag = 'page'
        if e.key == 'a' and (e.modifiers.ctrl or e.modifiers.meta):
            if tag == 'field':
                return
            ui_board.select_visible(backend)
            update_action_bar()
        elif e.key == 'Escape':
            clear_selection()
            update_action_bar()

    ui.keyboard(on_key=on_key)

    # A fresh page has an empty board. Forget what the previous client painted,
    # or the fingerprint guard will think "nothing changed" and never draw.
    _last_paint['fp'] = None
    _last_paint['force'] = True

    # Wire callbacks
    ui_board.on_open_detail = open_detail
    ui_board.on_flash_card = _flash_card
    ui_board.on_selection_change = update_action_bar
    ui_board.on_redraw = redraw_all
    ui_board.on_status_changed = redraw_all
    ui_board.on_assign_slots = action_assign_slots
    ui_board.on_download_pan = action_download_pan
    ui_list.on_open_detail = open_detail
    ui_list.on_flash_card = _flash_card
    ui_list.on_selection_change = update_action_bar
    ui_list.on_redraw = redraw_all
    ui_detail.on_status_changed = redraw_all
    ui_detail.on_close_detail = lambda: toggle_detail(False)

    # Connection (client setup + health check only — fast).
    connect()
    build_log_body()
    update_action_bar()
    # Deferred initial refresh: build the UI FIRST (spinner shown in the
    # board), then load data 0.5s later. Makes the window appear instantly
    # on cold start instead of waiting for all API calls.
    ui.timer(0.5, do_refresh, once=True)
    ui.timer(0.8, _auto_fit_detail, once=True)
    # Lock the page height so only the board columns scroll internally
    ui.query('body').classes('overflow-hidden h-screen')
    ui.query('.q-page').classes('h-screen overflow-hidden')
    # One poll timer, always: a page reload leaves the previous client's timer
    # running against dead elements - that is the "Client has been deleted"
    # flood, and it also means two clients refresh against each other.
    for old_timer in list(refs.get('_timers', [])):
        try:
            old_timer.deactivate()
        except Exception:                                # noqa: BLE001
            pass
    refs['_timers'] = [ui.timer(30.0, lambda: _poll_tick())]
    ui.timer(float(backend.config.get('poll_interval', 15)), watcher_tick_async)

async def watcher_tick_async():
    """Watcher pass off the event loop.

    watcher_tick() scans directories and uploads files - blocking I/O for
    potentially seconds, so it runs via run.io_bound. The board rebuild that
    used to follow (redraw_all) was the bigger problem: rebuilding every card
    in every column is pure Python/UI work ON the loop. Measured: with both
    timers active a plain GET / took 3-34 s instead of 23 ms, the event loop
    stalled in 8.5 s blocks, and the WebSocket handshake needed 7-18 s - so the
    browser never connected reliably and typing/dragging was lost. A watcher
    pass that finds nothing new has nothing to redraw; when it does find
    something, only the log panel and the affected columns change.
    """
    try:
        changed = await run.io_bound(backend.watcher_tick)
    except RuntimeError as e:
        if 'deleted' not in str(e):
            raise
        return
    except Exception as e:
        print(f'[watcher] {type(e).__name__}: {e}', flush=True)
        return
    try:
        # Rebuilding the log means tearing down and recreating up to 200 labels.
        # Doing that on every 15 s tick, changed or not, was the last half-second
        # of loop stall: the log only grows when a line is appended.
        seen = len(backend.log_lines)
        if seen != _last_paint.get("log_len") or _last_paint.get("log_dirty"):
            _last_paint["log_len"] = seen
            _last_paint["log_dirty"] = False
            build_log_body()
        changed = bool(changed)
        if changed:
            redraw_if_not_searching()
    except RuntimeError:
        pass          # client gone between the two steps

def connect():
    # Debug mode: demo data (FakeClient), no network, no PAT needed.
    # Enabled via Settings toggle (config.debug_mode) or env TGA_FAKE_CLIENT.
    if backend.config.get('debug_mode') or os.environ.get('TGA_FAKE_CLIENT') == '1':
        from fake_client import FakeClient
        backend.client = FakeClient()
        # NEVER call backend.refresh() here: connect() runs inside the page
        # build, i.e. on the event loop. refresh() does blocking HTTP, so the
        # loop stopped for its whole duration - measured: a WebSocket handshake
        # took 18 s instead of 5 ms, so the browser never finished connecting
        # and every server roundtrip (typing into the search field, drag &
        # drop, checkbox clicks) was silently lost. The data load is already
        # scheduled right after the UI exists (ui.timer(0.5, do_refresh)).
        redraw_all()
        ui.notify('Demo-Modus (FakeClient) aktiv', type='info')
        return
    url = backend.config.get('nomad_url', '')
    pat = backend.config.get('nomad_pat', '')
    if not url or not pat:
        ui.notify('NOMAD URL + PAT nicht konfiguriert (Config-Datei)',
                  type='warning')
        return
    backend.client = NomadClient(url, pat, verify=backend.config.get('verify_ssl', False))
    # No check_health() here: it is blocking HTTP on the event loop, and this
    # runs while the page is still being built. Measured: the WebSocket
    # handshake took 18 s instead of 5 ms, the browser gave up and every
    # server roundtrip was lost (search field dead, drag & drop dead).
    # do_refresh() reports the connection state anyway, off the loop.


def _clean_stale_bundles(max_age_hours: float = 24) -> int:
    """Delete unpacked _MEI directories that no running app owns any more.

    A onefile build unpacks itself into %TEMP%\\_MEIxxxxxx and removes it on a
    clean exit. If the process is killed (task manager, a crash, a machine
    shutdown), the folder stays - measured 688 MB of them on this PC after a
    day of testing. Updating the app makes it worse, because the update kills
    the old process on purpose.

    Only folders older than ``max_age_hours`` are touched, and only when no
    TGA_Operator process is running: deletion is safe but not reversible, so the
    app errs on the side of leaving something behind.
    """
    if os.name != 'nt' or not getattr(sys, 'frozen', False):
        return 0
    own = str(getattr(sys, '_MEIPASS', '') or '')
    # The bundle's own parent IS the directory the bootloader unpacks into. Using
    # tempfile.gettempdir() here was wrong: it honours TMPDIR while the
    # bootloader uses TEMP, so the sweep looked in the wrong folder and found
    # nothing (measured: a hermetic test shell exports TMPDIR).
    roots = []
    if own:
        roots.append(Path(own).parent)
    for var in ('TMP', 'TEMP'):
        value = os.environ.get(var)
        if value and Path(value) not in roots:
            roots.append(Path(value))
    candidates = []
    for root in roots:
        try:
            candidates.extend(p for p in root.glob('_MEI*')
                              if p.is_dir() and str(p) != own)
        except OSError:
            continue
    if not candidates:
        return 0

    # Another instance means a bundle somewhere is in use; skip the sweep rather
    # than guess which folder belongs to it. THIS process does not count, and a
    # onefile app is two processes (bootloader + its child), so comparing only
    # our own pid made the sweep a no-op every single time - the log said
    # "removed=0" while three 40-hour-old folders sat there.
    # The reliable signal is the command line: the app's processes are the ones
    # whose image path is this executable.
    try:
        out = subprocess.run(
            ['powershell', '-NoProfile', '-Command',
             "Get-CimInstance Win32_Process -Filter \"Name='TGA_Operator.exe'\" | "
             "ForEach-Object { \"$($_.ProcessId)|$($_.ExecutablePath)\" }"],
            capture_output=True, timeout=20)
        stdout = (out.stdout or b'').decode('utf-8', errors='replace')
        own_exe = str(Path(sys.executable).resolve()).lower()
        foreign = []
        for line in stdout.splitlines():
            pid_s, _, exe = line.strip().partition('|')
            if not pid_s.isdigit():
                continue
            if exe.strip().lower() != own_exe:
                foreign.append(pid_s)
        if foreign:
            return 0
    except Exception:
        return 0

    limit = time.time() - max_age_hours * 3600
    removed = 0
    for folder in candidates:
        try:
            if folder.stat().st_mtime > limit:
                continue
            shutil.rmtree(folder)
            removed += 1
        except OSError:
            continue
    return removed


def _server_port() -> int:
    """The HTTP port, from TGA_PORT or the default."""
    return int(os.environ.get('TGA_PORT', '8080'))


def _warmup_server():
    """Pay the one-time Python import cost (fastapi/uvicorn/pydantic load on
    the FIRST http request) before the user opens the window. A GET to a
    static asset warms the server WITHOUT building the whole page.
    Measured: first request after server start ~3.5s slower than warm."""
    import threading, time as _t
    import urllib.request

    def _hit():
        _t.sleep(2.5)  # give ui.run time to bind the port
        try:
            # DIT-281: use the configured port. This used to be hard-coded to
            # 8080, so the warm-up missed the server whenever TGA_PORT differed.
            urllib.request.urlopen(f'http://127.0.0.1:{_server_port()}/logo.png',
                                   timeout=10)
        except Exception:
            pass  # warmup is best-effort
    threading.Thread(target=_hit, daemon=True).start()


# The sign-in landing page is opened directly by the browser, before anyone has
# visited "/" - so the route has to exist at start-up, not on first page build.
_build_operator_login_landing()


if __name__ in {'__main__', '__mp_main__'}:
    # native window (pywebview) for the packaged EXE; browser mode for dev.
    native = os.environ.get('TGA_NATIVE', '1') != '0'
    if native:
        # Start MAXIMIZED (fills the screen minus taskbar — like a normal
        # Windows app), NOT fullscreen. pywebview supports 'maximized' in
        # create_window; nicegui only forwards width/height/fullscreen, so
        # pass it through window_args (merged into create_window in
        # native_mode._open_window).
        from nicegui import core
        core.app.native.window_args['maximized'] = True
    # Leftovers of earlier sessions (killed processes, previous updates). Doing
    # this at start keeps %TEMP% from growing into hundreds of MB unnoticed.
    # The outcome is logged: a sweep that silently does nothing is worse than no
    # sweep, because it looks like it works.
    try:
        _removed = _clean_stale_bundles()
        backend.log(f'Bundle cleanup: removed {_removed}', 'info')
        # Written next to the logs as well: the in-app log is a ring buffer in
        # memory and the operator may not open it, but this is the only trace of
        # a sweep that could not delete something.
        with open(Path.home() / '.tga_bundle_cleanup.log', 'a',
                  encoding='utf-8') as _fh:
            _fh.write(f'{time.strftime("%Y-%m-%d %H:%M:%S")} '
                      f'removed={_removed} '
                      f'meipass={getattr(sys, "_MEIPASS", "")!r}' + '\n')
    except Exception as _e:
        backend.log(f'Bundle cleanup skipped: {_e}', 'warn')
    _warmup_server()
    ui.run(title='TGA Operator',
           favicon=str(Path(__file__).parent / 'tga.png')
           if (Path(__file__).parent / 'tga.png').is_file() else None,
           dark=backend.config.get('dark_mode', False),
           native=native,
           port=_server_port(),
           # DIT-281: listen on loopback only. Binding to 0.0.0.0 makes Windows
           # Firewall intercept the process and ask for network access on every
           # start; nothing here needs to be reachable from another machine - the
           # operator works at the instrument's own PC and the NOMAD sign-in hands
           # the token to 127.0.0.1. TGA_HOST remains an explicit escape hatch:
           # if somebody sets it, that value is honoured.
           host=os.environ.get('TGA_HOST', '127.0.0.1'),
           # NiceGUI defaults to show=True, which launches the default
           # browser on every start. For the packaged EXE that is intended
           # (the operator has no URL bar), but when the app is started from
           # source for testing it spawns a window nobody asked for - and
           # every restart leaves another one behind. TGA_SHOW=0 keeps the
           # server headless; the default stays as before.
           show=os.environ.get('TGA_SHOW', '1') != '0',
           reload=False)