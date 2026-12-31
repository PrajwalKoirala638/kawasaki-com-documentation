#!/usr/bin/env python3
# Auto Git Sync (exits on any error; network errors are retried).
#
# 1. Compresses each new or changed PDF, smallest first, with PyMuPDF, then stages it.
#    Unchanged PDFs are ignored.
# 2. Uses the Git index as the "already compressed" marker.
# 3. Stages all other files as they are. Ignore patterns belong in .gitignore.
# 4. Pushes at 100 files, about 1 GB, or 12 hours, whichever comes first.
# 5. Commits before pulling. Retries failed pulls and pushes with a growing wait.
# 6. Compresses a PDF only when it is completely downloaded: no .part file, unchanged for
#    PDF_SETTLE_SECONDS and not seen open in another process.
# 7. Each PDF is compressed whole, signed ones too (the signature stops being valid).
#    The smaller copy replaces the original only if every page passes a health check and
#    its words, pictures, links, comments, form fields, bookmarks and attachments still
#    match. Otherwise the original is uploaded. Slight blurring is not detected.
# 8. A PDF that cannot be opened or has an unreadable page is DELETED (also when Git
#    tracks it), unless DELETE_INVALID_PDFS=false. A PDF that only causes library warnings
#    but can be read is kept and uploaded unchanged. With no memory limit, a PDF that gives a bad compressed
#    copy on every attempt is also DELETED. With a limit (the default) it is kept and not
#    uploaded. Nothing is restored from Git.
# 9. One process runs per repository (no lock file). PDF_WORKERS PDFs are compressed at
#    the same time, each in its own helper process. A PDF that runs out of memory there is
#    tried again alone, with all of the memory.
# 11. A background thread pushes, one commit (at most MAX_BATCH_SIZE files) at a time.
# 12. 1.1.1.1 and 8.8.8.8 are pinged every minute. Without internet, PDFs are still
#     compressed and committed; they are pushed when the connection is back.
# 10. PDF jobs have a memory limit (PDF_MEMORY_LIMIT_MB). PDFs that need more are kept,
#     not uploaded, and listed at every start (saved in .git/auto-sync-memory.json).
# Linux, macOS and Windows. On macOS and Windows there is no memory limit for PDF jobs, and a PDF that fails
# to compress is never deleted.
#
# Files the script uses or changes:
#   your PDFs                 read; replaced by a smaller copy; damaged ones may be deleted
#   other files               read and staged as they are
#   .git/auto-sync-tmp/       scratch copies (input.pdf, output.pdf), removed afterwards
#   .git/auto-sync-memory.json  PDFs that needed more memory
#   .git/auto-sync-blank.json   saved results of the empty-page check
#   .git/index, objects, refs   Git's records of staged files, commits and branches
#   .git/config               your name, email and the SSH address of the remote
#   .git/info/exclude         ignore rules for files too large to upload
#   ~/.ssh                    keys and known_hosts, read only
#
# Works with SHA-1 and SHA-256 repositories (local and remote must use the same one).
# Run: python3 upload.py (Windows: py upload.py)   (no arguments; change settings with environment variables)
# Install: pip install pymupdf psutil paramiko dulwich
# (tested with dulwich 1.2.22; other versions may break the SHA-256 support)
# No external programs are run.
#
# SSH keys (~/.ssh/config is NOT read):
#   SSH_KEY_PATH        private key file, or a folder of keys (default ~/.ssh)
#   SSH_KEY_PASSPHRASE  passphrase of the private key (never printed)
#   SSH_USERNAME        user name when the remote URL has none (default git)
#   SSH_USE_AGENT       true = try the keys in ssh-agent first
# The host name and port come from the remote URL; host keys from ~/.ssh/known_hosts.
# Only SSH is used: an http(s) remote URL is rewritten to SSH and saved.
# Git hooks, commit signing, Git LFS and submodules are not supported.

import collections  # counting
import filecmp  # byte comparison
import glob  # wildcard file name matching
import importlib.metadata  # package versions
import json  # saved list of PDFs that need more memory
import logging  # messages from the libraries
import hashlib  # text fingerprints
import multiprocessing  # worker processes with time limits
import getpass  # user name lookup
import os  # files, paths and environment variables
import platform  # operating system details
import re  # regular expressions
import reprlib  # shortened values for the log
import shutil  # file copying, moving and disk usage
import signal  # handling of stop signals
import socket  # single-instance lock
import sys  # arguments, output streams and exit
import tempfile  # temporary files and folders
import threading  # background log readers
import time  # clock and sleeping
import traceback  # details of unexpected errors
import zlib  # packs the page snapshots used by the visual check
import urllib.parse  # splits remote URLs
from types import SimpleNamespace  # simple object with named attributes

if sys.platform == "win32":
    import ctypes  # Windows system calls
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
else:
    import fcntl  # file locks
    import resource  # memory limit for PDF helper processes

try:  # these packages are not part of Python
    import psutil  # finds files that other processes have open
    import dulwich.client  # Git over SSH
    import paramiko  # SSH connections
    from dulwich import porcelain  # repository status
    from dulwich.index import build_file_from_blob, commit_tree, index_entry_from_stat
    from dulwich.object_store import ObjectStoreGraphWalker, iter_tree_contents
    from dulwich.objects import Commit
    from dulwich.repo import Repo
    import pymupdf  # PDF checking, and compression
except ImportError as import_error:  # one of them is missing
    sys.exit(
        f"upload.py: missing package ({import_error.name}). Run: pip install pymupdf psutil paramiko dulwich"
    )  # explain and stop

# ---------------- Options (environment variable > default) ----------------

OPTION_DEFINITIONS = (  # each entry: name, default, kind, meaning
    (
        "CHECK_BLANK_PAGES_AT_START",
        "true",
        "boolean",
        "true = list new or changed PDFs with empty pages",
    ),
    (
        "GIT_USER_NAME",
        "Prajwal Koirala",
        "text",
        "Name written into commits; saved in .git/config",
    ),
    (
        "GIT_USER_EMAIL",
        "273113883+PrajwalKoirala638@users.noreply.github.com",
        "text",
        "Email written into commits; saved in .git/config",
    ),
    (
        "PDF_WORKERS",
        "auto",
        "text",
        "PDFs compressed at the same time (auto = by CPU cores, CPU load and free memory)",
    ),
    (
        "PING_INTERVAL_SECONDS",
        "60",
        "positive",
        "How often to check for internet",
    ),
    (
        "PDF_MEMORY_LIMIT_MB",
        "auto",
        "text",
        "Memory for one PDF job (auto = 75% of what is free, 0 = no limit)",
    ),
    (
        "REPOSITORY_DIRECTORY",
        "auto",
        "text",
        "Repository to watch (auto = the current directory)",
    ),  # folder to watch
    (
        "CHECK_INTERVAL_SECONDS",
        "30",
        "positive",
        "Seconds to sleep between repository checks",
    ),  # loop pause
    (
        "MAX_BATCH_SIZE",
        "100",
        "positive",
        "Maximum number of files in one commit/push",
    ),  # file limit
    (
        "MAX_BATCH_BYTES",
        "1000000000",
        "positive",
        "Stop adding files at about this many bytes",
    ),  # size limit
    (
        "MAX_SECONDS_BETWEEN_PUSHES",
        "3600",
        "positive",
        "Force a push after this many seconds",
    ),  # time limit
    (
        "GITHUB_MAX_FILE_BYTES",
        "104857600",
        "positive",
        "Files larger than this are not uploaded",
    ),  # GitHub limit
    (
        "PDF_IMAGE_DPI",
        "150",
        "positive",
        "Images above this resolution (plus 10%) are downsampled",
    ),  # resolution
    (
        "PDF_IMAGE_QUALITY",
        "65",
        "positive",
        "JPEG quality for recompressed images (1-100)",
    ),  # image quality
    (
        "COMPRESSION_TIMEOUT_SECONDS",
        "21600",
        "positive",
        "Time limit for one compression",
    ),  # compression limit
    (
        "MAX_COMPRESSION_ATTEMPTS",
        "3",
        "positive",
        "Attempts to get a good copy",
    ),  # retry limit
    (
        "PDF_TIMEOUT_SECONDS",
        "21600",
        "positive",
        "Time limit for one check",
    ),  # check limit
    (
        "GIT_NETWORK_TIMEOUT_SECONDS",
        "21600",
        "positive",
        "Time limit for one fetch or push",
    ),  # network limit
    (
        "NETWORK_RETRY_DELAY_SECONDS",
        "30",
        "positive",
        "Wait before the first network retry",
    ),  # first wait
    (
        "NETWORK_RETRY_MAX_DELAY_SECONDS",
        "600",
        "positive",
        "Longest wait between retries",
    ),  # longest wait
    (
        "NETWORK_MAX_ATTEMPTS",
        "0",
        "number",
        "Give up after this many failures (0 = never)",
    ),  # failure limit
    (
        "MIN_FREE_DISK_MB",
        "1024",
        "number",
        "Exit when free disk space drops below this",
    ),  # disk limit
    (
        "HEARTBEAT_SECONDS",
        "60",
        "positive",
        "How often to log a status line",
    ),  # status interval
    (
        "PDF_SETTLE_SECONDS",
        "30",
        "number",
        "A file must be unchanged this long before use",
    ),  # settle time
    (
        "DELETE_INVALID_PDFS",
        "true",
        "boolean",
        "true = delete damaged PDFs",
    ),  # deletion switch
    (
        "LOG_LEVEL_NUMBER",
        "1",
        "level",
        "1=DEBUG (everything), 2=INFO, 3=WARN, 4=FATAL",
    ),  # verbosity
    (
        "SSH_KEY_PATH",
        "~/.ssh",
        "text",
        "Private SSH key file, or a folder of keys",
    ),  # private key
    (
        "SSH_USERNAME",
        "git",
        "text",
        "SSH user when the remote URL has none",
    ),  # user name
    ("SSH_USE_AGENT", "true", "boolean", "true = try ssh-agent first"),  # agent switch
    (
        "EXTRA_LOG_FILES",
        "",
        "text",
        "Other log files to merge into this output",
    ),  # extra logs
)  # end of the option table

IS_LINUX = sys.platform.startswith("linux")  # some features exist only there
TESTED_DULWICH_VERSION = "1.2.22"  # the SHA-256 fixes rely on its internals
LEVEL_NUMBERS = {
    "DEBUG": 1,
    "WARN": 3,
    "FATAL": 4,
}  # other level names count as INFO (2)
MEMORY_PATTERN = re.compile(r"memory|alloc", re.IGNORECASE)  # ran short of memory
DAMAGE_PATTERN = re.compile(  # warnings that show a PDF is damaged
    r"zlib error|format error|syntax error|premature end|unexpected eof|corrupt"  # broken content
    r"|cannot find object|broken xref",  # broken structure
    re.IGNORECASE,  # upper and lower case are equal
)  # end of the pattern

configuration = SimpleNamespace(LOG_LEVEL_NUMBER=1)  # option values, filled at startup

runtime_state = SimpleNamespace(  # values that change while the script runs
    skipped_pdfs={},  # path -> signature of PDFs left alone until they change
    work_directory="",  # private temporary folder
    staging_directory="",  # folder for atomic replacement
    lock_socket=None,  # held while this process runs
    repository=None,  # dulwich repository object
    online=False,  # result of the last internet check
    thread_error=None,  # problem found by a background thread
    started=0,  # time the main loop began
    last_push=0,  # time of the last push
    last_heartbeat=0,  # time of the last status line
    cycle=0,  # passes through the main loop
    compressed=0,  # PDFs made smaller
    kept=0,  # PDFs kept unchanged
    oversized=0,  # PDFs too large for GitHub
    deleted=0,  # PDFs deleted
    bytes_before=0,  # PDF bytes before compression
    bytes_after=0,  # PDF bytes after compression
    pushes=0,  # successful pushes
    files_pushed=0,  # files uploaded
    bytes_pushed=0,  # bytes uploaded
    status_message=None,  # last "where things stand" message
    status_logged=0,  # when it was last printed
    progress_logged=0,  # when the last progress report was printed
    finished=0,  # PDF jobs finished in this run
)  # end of the runtime state


git_lock = threading.RLock()  # one thread at a time uses the repository and totals
stopping = threading.Event()  # set when the script is shutting down
wake_scheduler = threading.Event()  # a PDF job has finished
wake_pusher = threading.Event()  # there may be something to push
thread_local = threading.local()  # per PDF job: memory failure and solo mode


# Runs the decorated function while holding git_lock, because the Dulwich repository
# must not be used by two threads at once.
# What it does and why: Only one thread at a time may use the Git repository, so
#   others wait their turn here.
# Files used or changed: none directly.
def with_git_lock(function):
    def locked(*arguments, **keywords):
        asked = time.monotonic()
        with git_lock:
            waited = time.monotonic() - asked
            if waited >= 1:
                write_log_message(
                    "DEBUG",
                    f"{function.__name__} waited {waited:.1f}s for the repository",
                )
            return function(*arguments, **keywords)

    return locked


# Raised for problems that make it unsafe or pointless to continue, such as merge
# conflicts, a full disk or an unreachable remote. main() catches it, logs it at FATAL
# level and exits with code 1.
class FatalError(Exception):  # a serious problem that stops the script
    pass  # no extra behaviour needed


# Raised by the signal handler on Ctrl+C or SIGTERM so the script can leave whatever it
# is doing and clean up. It derives from BaseException, so the many "except Exception"
# blocks cannot swallow it.
class StopSignal(BaseException):  # raised on Ctrl+C or termination
    pass  # BaseException, so "except Exception" cannot swallow it


# ---------------- Logging ----------------

# Plain-language explanation added to every log message, by the function writing it.
EXPLANATIONS = {
    "with_git_lock": (
        "Only one thread at a time may use the Git repository, so others wait their turn here",
        "none directly",
    ),
    "log_function_call": (
        "Records when each function starts and ends, the values it received and how long it took, for troubleshooting",
        "none",
    ),
    "log_system_event": (
        "Reports file and network actions made by Python code, including inside libraries",
        "none itself; it only reports",
    ),
    "log_server_progress": (
        "Passes on the progress text sent by the Git server during a download or upload",
        "none",
    ),
    "write_decision_message": (
        "Explains why a file was accepted for this batch, postponed or skipped",
        "none",
    ),
    "log_step": (
        "Tells you which stage one PDF has reached, so a long wait can be understood",
        "the PDF named in the message",
    ),
    "log_progress": ("Summarises finished, running and queued PDF jobs", "none"),
    "decide_worker_count": (
        "Chooses how many jobs run at once, from CPU cores, current CPU load and free memory; more workers are faster but need more memory",
        "reads system figures only",
    ),
    "apply_options": (
        "Loads each setting from an environment variable or its default and rejects invalid values before any work begins",
        "none",
    ),
    "log_all_options": (
        "Lists every setting in use, so you can see why the script behaves as it does",
        "none",
    ),
    "fetch_remote": (
        "Downloads new commits from the remote branch without touching your working files",
        "writes Git objects and the tracking reference inside .git",
    ),
    "push_remote": (
        "Uploads one commit to the remote repository over SSH",
        "reads Git objects in .git and your SSH keys; updates the tracking reference",
    ),
    "inspect_pdf_file": (
        "Checks that a PDF opens, every page parses and stored data decodes, so damaged files are not uploaded",
        "reads a private copy or the compressed copy; changes nothing",
    ),
    "compress_pdf": (
        "Makes a smaller copy by downsampling sharp pictures and removing unused data",
        "reads input.pdf and writes output.pdf in .git/auto-sync-tmp; your original is not touched",
    ),
    "execute_in_worker": (
        "Runs one job in a separate process, so a crash or hang cannot stop the main script",
        "whatever that job uses",
    ),
    "wait_for_answer": (
        "Waits for a helper process and reports that it is still working",
        "none",
    ),
    "run_in_worker_process": (
        "Starts a helper process, enforces its time limit and collects the result",
        "whatever that job uses",
    ),
    "wait_before_retry": (
        "Pauses after a failure, so a temporary problem has time to clear",
        "none",
    ),
    "follow_log_file": (
        "Copies new lines of another program's log into this output",
        "reads the files named in EXTRA_LOG_FILES",
    ),
    "start_following_extra_logs": (
        "Starts a reader for each extra log file you listed",
        "reads the files named in EXTRA_LOG_FILES",
    ),
    "log_statistics": (
        "Totals what has been compressed, kept, deleted and uploaded since the script started",
        "none",
    ),
    "log_heartbeat_if_due": (
        "A regular sign that the script is alive, with batch size and free disk space",
        "reads disk usage only",
    ),
    "acquire_single_instance_lock": (
        "Stops a second copy of the script from working on the same repository at the same time",
        "creates no file (on macOS it locks the repository folder)",
    ),
    "enter_repository_root": (
        "Finds the repository and refuses to start if it is in an unsafe state, such as an unresolved conflict",
        "reads .git and .gitattributes",
    ),
    "prepare_temporary_directory": (
        "Creates a clean scratch folder and removes leftovers from an earlier run",
        "deletes and recreates .git/auto-sync-tmp",
    ),
    "convert_remote_to_ssh": (
        "Rewrites a web address for the remote into SSH form, because only SSH is supported",
        "may change .git/config",
    ),
    "verify_remote_access": (
        "Checks the remote address and SSH key path before real work starts",
        "reads .git/config; may change it",
    ),
    "verify_free_disk_space": (
        "Stops the script before a full disk can damage files",
        "reads disk usage only",
    ),
    "log_environment_report": (
        "Records versions, hardware and repository state for troubleshooting",
        "reads the repository; changes nothing",
    ),
    "stage_paths": (
        "Marks files to go into the next commit, like git add",
        "changes .git/index and adds Git objects",
    ),
    "add_local_ignore_rule": (
        "Makes Git ignore a path on this computer only",
        "changes .git/info/exclude; your .gitignore is untouched",
    ),
    "exclude_oversized_file": (
        "Keeps a file that is too large for GitHub out of the upload",
        "the file stays on disk; .git/info/exclude gets a rule",
    ),
    "is_pdf_finished_downloading": (
        "Makes sure a PDF is complete and not in use before it is handled",
        "looks at the PDF and any matching .part file",
    ),
    "list_pdfs_to_compress": (
        "Picks new or changed PDFs that are ready, smallest first",
        "reads file sizes and times",
    ),
    "list_other_changed_files": (
        "Picks non-PDF changes and deletions that fit in this batch",
        "reads file sizes and times",
    ),
    "validate_source_pdf": (
        "Reports whether a PDF is good, damaged, flawed or could not be checked",
        "reads the copy being checked",
    ),
    "handle_invalid_pdf": (
        "Decides what happens to a PDF that failed its check: keep and skip it, or delete it if proven damaged",
        "MAY DELETE the damaged PDF from disk when DELETE_INVALID_PDFS is true",
    ),
    "compare_page_text": (
        "Confirms that no page lost or changed text during compression",
        "uses results already read",
    ),
    "log_page_sizes": (
        "Shows where space was saved, page by page",
        "uses results already read",
    ),
    "log_inventory": (
        "Lists what was found inside a PDF before compression",
        "uses results already read",
    ),
    "compare_content": (
        "Confirms words, pictures, links, forms, bookmarks and appearance still match",
        "uses results already read",
    ),
    "compress_with_retries": (
        "Tries compression several times and accepts only a copy that passes every check",
        "writes and removes output.pdf in .git/auto-sync-tmp",
    ),
    "replace_original_atomically": (
        "Swaps your original PDF for the checked smaller copy",
        "REPLACES the original PDF through a temporary file in .git/auto-sync-tmp",
    ),
    "test_compressor": (
        "Tries a blank PDF to see whether the library itself is broken before blaming your file",
        "creates and removes temporary files",
    ),
    "process_pdf_in_folder": (
        "Takes one PDF through checking, compression, verification and staging",
        "reads your PDF; may replace or delete it; stages it in .git/index",
    ),
    "load_memory_list": (
        "Reads which PDFs earlier needed more memory",
        "reads .git/auto-sync-memory.json",
    ),
    "save_memory_list": (
        "Saves which PDFs need more memory, for the next run",
        "writes .git/auto-sync-memory.json",
    ),
    "update_memory_list": (
        "Adds or removes a PDF from the needs-more-memory list",
        "reads and writes .git/auto-sync-memory.json",
    ),
    "log_memory_list": (
        "Shows PDFs still waiting for more memory",
        "reads and may rewrite .git/auto-sync-memory.json",
    ),
    "scan_for_blank_pages": (
        "Draws every page of new or changed PDFs and reports empty ones; it only reports",
        "reads those PDFs; writes .git/auto-sync-blank.json",
    ),
    "is_batch_ready": (
        "Decides whether the file count, size or time limit means it is time to commit",
        "none",
    ),
    "stage_other_changed_files": (
        "Stages non-PDF changes and deletions as they are",
        "changes .git/index",
    ),
    "ensure_identity": (
        "Makes sure commits have an author name and email",
        "may change .git/config",
    ),
    "commit_staged_batch": (
        "Records all staged changes as one commit on this computer; nothing is uploaded yet",
        "writes Git objects and moves the branch in .git",
    ),
    "update_working_files": (
        "Brings your folder in line with downloaded commits without overwriting uncommitted work",
        "may write or delete working files and .git/index",
    ),
    "rebase_onto_upstream": (
        "Re-applies your local commits on top of newer remote ones",
        "changes .git and possibly working files",
    ),
    "check_internet": (
        "Tests the internet connection; compression continues even without it",
        "none",
    ),
    "push_oldest_commit": (
        "Downloads remote changes, then uploads the oldest waiting commit",
        "changes .git; may update working files with incoming changes",
    ),
    "push_in_background": (
        "Uploads commits while compression carries on, waiting longer after each failure",
        "as for push_oldest_commit",
    ),
    "run_guarded": ("Passes a background thread's failure to the main thread", "none"),
    "start_thread": ("Starts work that runs alongside the main loop", "none"),
    "process_pdf": (
        "Runs one PDF job and schedules a solo retry if it ran out of memory",
        "as for process_pdf_in_folder",
    ),
    "start_pdf_jobs": (
        "Gives ready PDFs to free workers while the batch has room",
        "the queued PDFs",
    ),
    "run_synchronization": (
        "Performs startup checks, then repeatedly compresses, stages and commits until stopped",
        "the whole repository",
    ),
    "log_overview": (
        "Shows what each worker, the queue and the upload are doing",
        "reads .git",
    ),
    "log_completion_status": (
        "Says whether anything is left to compress or upload",
        "reads repository status",
    ),
    "clean_up": (
        "Stops background work and removes scratch files when the script ends",
        "deletes .git/auto-sync-tmp",
    ),
    "main": (
        "Starts the script and turns each kind of ending into an exit code",
        "none directly",
    ),
    "hide_secrets": (
        "Removes passwords and tokens from web addresses before they are printed",
        "none",
    ),
    "format_bytes": ("Turns a byte count into readable units", "none"),
    "format_duration": ("Turns seconds into hours, minutes and seconds", "none"),
    "get_available_megabytes": ("Measures free space on a disk", "reads disk usage"),
    "get_available_memory_megabytes": (
        "Measures memory usable without swapping",
        "reads system figures",
    ),
    "get_cpu_count": (
        "Counts the CPU cores available to the script",
        "reads system figures",
    ),
    "get_memory_budget_megabytes": (
        "Sets the memory allowance of one PDF job (Linux only)",
        "reads system figures",
    ),
    "limit_memory": (
        "Applies that allowance to a helper process, so it cannot exhaust the computer",
        "none",
    ),
    "get_file_signature": (
        "Takes a file's time and size, used to notice changes made while it is processed",
        "reads file details only",
    ),
    "remove_file": ("Deletes a file if it exists", "DELETES the file it is given"),
    "calculate_checksum": (
        "Builds a stable number used to name the single-instance lock",
        "none",
    ),
    "list_remote": (
        "Tests the login and checks that both repositories use the same hash format",
        "reads SSH keys and .git",
    ),
    "take_inventory": (
        "Records what a PDF contains, to compare before and after compression",
        "reads the PDF copy",
    ),
    "measure_page_bytes": (
        "Estimates how much space each page uses",
        "reads the PDF copy",
    ),
    "get_paths_with_status": (
        "Asks Git which files are new, changed, deleted or staged",
        "reads the repository",
    ),
    "get_changed_pdfs": (
        "Lists PDFs that are new or differ from what Git has; unchanged ones are ignored",
        "reads the repository",
    ),
    "is_open_elsewhere": (
        "Checks whether another program is using a file",
        "does not read its content",
    ),
    "validate_pdf_before_opening": (
        "A quick check for an empty file or a missing PDF header",
        "reads the first 1024 bytes",
    ),
    "flush_to_disk": (
        "Waits until data is safely on the disk before relying on it",
        "the file or folder given",
    ),
    "compress_and_stage_pdf": (
        "Gives one PDF its own scratch folder and removes it afterwards",
        "a folder in .git/auto-sync-tmp",
    ),
    "find_blank_pages": (
        "Looks for pages with nothing visible in one PDF",
        "reads that PDF only",
    ),
    "replay_commit": (
        "Rebuilds one local commit on a newer base and stops on a conflict",
        "writes Git objects in .git",
    ),
    "ping_host": ("Contacts one well-known address to test the connection", "none"),
    "watch_internet": ("Repeats the internet check in the background", "none"),
    "get_oldest_unpushed_commit": (
        "Finds the next commit that still has to be uploaded",
        "reads .git",
    ),
    "stop_background_work": (
        "Ends helper processes and threads before the script exits",
        "none directly",
    ),
    "commit_batch": (
        "Commits the staged batch and wakes the upload thread",
        "changes .git",
    ),
}

log_lock = threading.RLock()  # keeps lines from different threads apart


# Prints one log line: local time with milliseconds, level, process id, name of the
# calling function, then the message. Messages below LOG_LEVEL_NUMBER are dropped.
# caller_depth says how many stack frames up the function to be named is. A lock stops
# threads from mixing their lines.
# In more detail: Every message goes through here, so all lines share one layout.
#   Messages below the chosen level are dropped, passwords in web addresses are
#   hidden and the plain-language explanation is added at the end.
def write_log_message(level, message, caller_depth=1):  # print one log line
    if (
        LEVEL_NUMBERS.get(level, 2) < configuration.LOG_LEVEL_NUMBER
    ):  # below the chosen level
        return  # print nothing
    with log_lock:  # one thread at a time
        now = time.time()  # current time with fractions
        timestamp = time.strftime(
            "%Y-%m-%d %H:%M:%S", time.localtime(now)
        )  # local date and time
        milliseconds = int(now * 1000) % 1000  # for ordering fast events
        function_name = sys._getframe(caller_depth).f_code.co_name  # who is logging
        if function_name in EXPLANATIONS:
            what, files = EXPLANATIONS[function_name]
            message = f"{message} || WHAT IS HAPPENING: {what}. || FILES: {files}."
        print(
            f"{timestamp}.{milliseconds:03d} [{level:<7}] [pid {os.getpid()} {threading.current_thread().name}] {function_name}: {hide_secrets(str(message))}",
            flush=True,
        )  # console


# ---------------- Detailed logging ----------------

# Small functions called so often that tracing them would bury everything else.
UNTRACED_FUNCTIONS = {
    "describe_file",
    "write_log_message",
    "write_decision_message",
    "log_function_call",
    "log_system_event",
    "hide_secrets",
    "emit",
    "locked",
    "is_pdf",
    "format_bytes",
    "format_duration",
    "get_current_time",
    "stop_if_out_of_memory",
}
# Actions of Python that change files or use the network.
LOGGED_EVENTS = {
    "os.mkdir",
    "os.remove",
    "os.rename",
    "os.rmdir",
    "os.chmod",
    "shutil.copyfile",
    "shutil.copymode",
    "shutil.move",
    "shutil.rmtree",
    "socket.getaddrinfo",
    "socket.connect",
    "socket.bind",
}


# Removes user names, passwords and tokens from web addresses.
# What it does and why: Removes passwords and tokens from web addresses before they
#   are printed.
# Files used or changed: none.
def hide_secrets(text):
    return re.sub(r"(https?://)[^/@\s'\"]+@", r"\1***@", text)


# Shortens long values so that one value cannot flood the console.
class ShortRepr(reprlib.Repr):
    def __init__(self):
        super().__init__()
        self.maxstring = self.maxother = 200
        self.maxlist = self.maxtuple = self.maxdict = self.maxset = 5

    def repr_str(self, value, level):
        return super().repr_str(hide_secrets(value), level)

    def repr_bytes(self, value, level):
        return repr(value) if len(value) <= 80 else f"<{len(value)} bytes>"


short_repr = ShortRepr().repr
call_times = threading.local()  # when each running function started, per thread


# Logs every function of this script: the values it was given, what it returned and how
# long it took.
# What it does and why: Records when each function starts and ends, the values it
#   received and how long it took, for troubleshooting.
# Files used or changed: none.
def log_function_call(frame, event, argument):
    code = frame.f_code
    if (
        event not in ("call", "return")
        or code.co_filename != __file__
        or code.co_name in UNTRACED_FUNCTIONS
        or code.co_name.startswith("<")
    ):
        return
    try:  # an error here would silently switch the tracing off
        started = call_times.__dict__.setdefault("started", {})
        if event == "call":
            started[id(frame)] = time.monotonic()
            names = code.co_varnames[: code.co_argcount + code.co_kwonlyargcount]
            values = ", ".join(
                f"{name}={short_repr(frame.f_locals.get(name))}" for name in names
            )
            message = f"started ({values})"
        else:
            took = time.monotonic() - started.pop(id(frame), time.monotonic())
            message = f"ended after {took:.3f}s, returned {short_repr(argument)}"
    except Exception as error:
        message = f"{event} (values cannot be shown: {type(error).__name__})"
    write_log_message("DEBUG", message, caller_depth=2)


# Explains what a file is for, judging by where it is.
def describe_file(path):
    path = path.replace(os.sep, "/")
    for part, meaning in (
        ("auto-sync-tmp", "temporary scratch file, removed automatically"),
        ("auto-sync-memory", "list of PDFs that need more memory"),
        ("auto-sync-blank", "saved results of the empty-page check"),
        (".git/objects", "Git's stored file contents and commits"),
        (".git/index", "Git's list of what goes into the next commit"),
        (".git/refs", "Git's pointer to a branch"),
        (".git/", "Git's own settings and records"),
    ):
        if part in path:
            return meaning
    if path.lower().endswith(".pdf"):
        return "one of your PDF documents"
    return "a file in or used by your project"


# Logs files that Python code opens, renames or deletes, and network connections,
# including those made inside libraries. Writing, renaming and deleting are shown at
# INFO level; reading only at DEBUG. Files opened inside the PDF library's own C code
# are not seen here; the compression messages describe those.
def log_system_event(event, arguments):
    if event == "open":
        path, mode = arguments[0], arguments[1] or "r"
        if not isinstance(path, (str, bytes)):
            return
        path = os.fsdecode(path)
        if path.endswith((".py", ".pyc", ".so", ".pyd")) or path.startswith(
            ("/proc", "/sys")
        ):
            return  # the program's own files and system figures
        writing = any(letter in mode for letter in "wax+")
        level = "DEBUG" if not writing or ".git" in path else "INFO"
        action = "OPENING TO WRITE" if writing else "OPENING TO READ"
        write_log_message(level, f"{action} '{path}' ({describe_file(path)})")
    elif event in LOGGED_EVENTS:
        # the socket object is left out; only the address is of interest
        shown = (
            arguments[1:] if event.startswith(("socket.c", "socket.b")) else arguments
        )
        text = f"{event}: {', '.join(map(repr, shown))}"
        level = "DEBUG"
        if event in ("os.remove", "os.rename", "shutil.move", "shutil.copyfile"):
            first = os.fsdecode(shown[0]) if isinstance(shown[0], (str, bytes)) else ""
            text += f" ({describe_file(first)})"
            level = "INFO"
        write_log_message(level, f"FILE OR NETWORK ACTION {text}")


# Sends the messages of Paramiko (SSH) and Dulwich (Git) to the console.
class ConsoleLogHandler(logging.Handler):
    seen = set()

    def emit(self, record):
        message = f"{record.name}: {record.getMessage()}"
        # Dulwich repeats the same configuration lines thousands of times: show once
        if record.name == "dulwich.config":
            if message in self.seen:
                return
            self.seen.add(message)
        write_log_message("DEBUG", message)


# Turns on the detailed logging in this process. Called in the main process and in
# every helper process.
# In more detail: Only used at level 1. It also captures messages from the SSH and
#   Git libraries and traces every function, which is useful for finding faults but
#   very wordy.
def start_detailed_logging():
    handler = ConsoleLogHandler()
    for name in ("paramiko", "dulwich"):
        logger = logging.getLogger(name)
        logger.setLevel(logging.DEBUG)
        logger.addHandler(handler)
    sys.addaudithook(log_system_event)
    threading.setprofile(log_function_call)  # threads started from now on
    sys.setprofile(log_function_call)  # this thread


# Shows the progress messages that the Git server sends during fetch and push.
# What it does and why: Passes on the progress text sent by the Git server during a
#   download or upload.
# Files used or changed: none.
def log_server_progress(data):
    for line in data.decode(errors="replace").replace("\r", "\n").splitlines():
        if line.strip():
            write_log_message("DEBUG", f"server: {line.strip()}")


# Logs, at DEBUG level, why a file was accepted or passed over. It names the function
# that made the decision rather than this helper.
# What it does and why: Explains why a file was accepted for this batch, postponed
#   or skipped.
# Files used or changed: none.
def write_decision_message(message):  # approve and deny messages
    write_log_message(
        "DEBUG", message, caller_depth=2
    )  # name the function that decided


# ---------------- Small helpers ----------------


PROGRESS_SECONDS = 15  # how often to report progress while PDFs are being worked on
current_steps = {}  # worker name -> (path, what it is doing, when that began)


# Says which step a PDF has reached.
# What it does and why: Tells you which stage one PDF has reached, so a long wait
#   can be understood.
# Files used or changed: the PDF named in the message.
def log_step(path, step):
    current_steps[threading.current_thread().name] = (path, step, time.monotonic())
    write_log_message("INFO", f"NOW {step}: '{path}'")


# Every PROGRESS_SECONDS, sums up what the workers are doing and what is still queued.
# What it does and why: Summarises finished, running and queued PDF jobs.
# Files used or changed: none.
def log_progress():
    now = time.monotonic()
    if not (jobs or waiting) or now - runtime_state.progress_logged < PROGRESS_SECONDS:
        return
    runtime_state.progress_logged = now
    write_log_message(
        "INFO",
        f"PROGRESS: {runtime_state.finished} PDF(s) finished, {len(jobs)} in progress, "
        f"{len(waiting)} waiting in the queue (more may be found later)",
    )
    for name, (path, step, since) in sorted(current_steps.copy().items()):
        write_log_message(
            "INFO", f"PROGRESS {name}: {step} '{path}' for {int(now - since)}s"
        )


# Turns a byte count into readable text using 1024-based units, for example 1536 becomes
# "1.5 KiB". Plain bytes are shown without a decimal.
# What it does and why: Turns a byte count into readable units.
# Files used or changed: none.
def format_bytes(byte_count):  # readable size such as 12.3 MiB
    units = ("B", "KiB", "MiB", "GiB", "TiB")  # unit names
    unit_index = 0  # start with bytes
    while byte_count >= 1024 and unit_index < len(units) - 1:  # a larger unit fits
        byte_count /= 1024  # convert to that unit
        unit_index += 1  # remember the unit
    if unit_index == 0:  # still plain bytes
        return f"{int(byte_count)} B"  # no decimals
    return f"{byte_count:.1f} {units[unit_index]}"  # one decimal


# Turns a number of seconds into text such as 1h05m09s for the log.
# What it does and why: Turns seconds into hours, minutes and seconds.
# Files used or changed: none.
def format_duration(seconds):  # hours, minutes and seconds
    return f"{seconds // 3600}h{seconds % 3600 // 60:02d}m{seconds % 60:02d}s"  # build the text


# Returns the free disk space, in megabytes, of the filesystem that holds the given
# path.
# What it does and why: Measures free space on a disk.
# Files used or changed: reads disk usage.
def get_available_megabytes(path):  # free disk space
    return shutil.disk_usage(path).free // (1024 * 1024)  # bytes to megabytes


# Returns the memory that can be used without swapping, or 0 when it cannot be read,
# meaning "unknown".
# What it does and why: Measures memory usable without swapping.
# Files used or changed: reads system figures.
def get_available_memory_megabytes():  # usable memory, 0 = unknown
    try:
        return psutil.virtual_memory().available // (1024 * 1024)
    except (OSError, psutil.Error):
        return 0


# Number of CPU cores this process may use.
# What it does and why: Counts the CPU cores available to the script.
# Files used or changed: reads system figures.
def get_cpu_count():
    if hasattr(os, "sched_getaffinity"):  # Linux
        return len(os.sched_getaffinity(0))
    return os.cpu_count() or 1


# Looks for a cgroup v2 memory limit on the process's own group (containers and systemd
# services use these) and returns how much room is left under it. Returns None when
# there is no limit or it cannot be read. Parent groups and cgroup v1 are not checked.
# In more detail: Containers can have less memory than the whole computer. Reading
#   their limit avoids starting more work than the container can hold.
def get_free_container_megabytes():  # room left under a container limit, or None
    try:  # cgroup v2; "max" means no limit
        with open("/proc/self/cgroup") as group_file:
            group = group_file.read().strip().rsplit("::", 1)[-1]
        folder = os.path.join("/sys/fs/cgroup", group.lstrip("/"))
        with open(os.path.join(folder, "memory.max")) as limit_file:
            limit = int(limit_file.read())
        with open(os.path.join(folder, "memory.current")) as used_file:
            used = int(used_file.read())
    except (OSError, ValueError):
        return None
    return max(limit - used, 0) // (1024 * 1024)


# Chooses how many workers to run from this computer's state right now: CPU cores this
# process may use, cores already busy, and free memory (also under a container limit).
# What it does and why: Chooses how many jobs run at once, from CPU cores, current
#   CPU load and free memory; more workers are faster but need more memory.
# Files used or changed: reads system figures only.
def decide_worker_count(job, megabytes_per_worker):
    cores = get_cpu_count()
    percent = psutil.cpu_percent(interval=1)  # load over one second
    idle = max(1, cores - int(cores * percent / 100))
    free = get_available_memory_megabytes()  # 0 = unknown
    container = get_free_container_megabytes()
    if container is not None:
        free = min(free, container) if free else container
    fits = free // megabytes_per_worker if free or container is not None else 1
    workers = max(1, min(idle, fits, 8))
    write_log_message(
        "INFO",
        f"Workers for {job}: {workers}. CPU cores {cores}, {percent:.0f}% busy, "
        f"{idle} free; memory {free} MB, enough for {fits} at {megabytes_per_worker} MB each",
    )
    return workers


# Decides how much extra memory one PDF job may use. A number in PDF_MEMORY_LIMIT_MB is
# used as given (0 means no limit). "auto" takes 75% of the free memory, or of the room
# left in the container if that is smaller. Returns 0 (no limit) if free memory is
# unknown.
# What it does and why: Sets the memory allowance of one PDF job (Linux only).
# Files used or changed: reads system figures.
def get_memory_budget_megabytes():  # memory one PDF job may use, 0 = no limit
    if not IS_LINUX:  # the limit cannot be enforced elsewhere
        return 0
    if configuration.PDF_MEMORY_LIMIT_MB != "auto":
        return int(configuration.PDF_MEMORY_LIMIT_MB)
    free = get_available_memory_megabytes()  # 0 = unknown
    container = get_free_container_megabytes()
    if container is not None:
        free = min(free, container) if free else container
    elif not free:
        return 0
    # parallel jobs share the memory; a job running alone gets all of it
    share = 1 if getattr(thread_local, "solo", False) else configuration.PDF_WORKERS
    return max(free * 3 // 4 // share, 1)


# Runs inside a PDF helper process. Sets RLIMIT_AS to the address space already in use
# plus the given budget, so allocations beyond it fail in this process only. The main
# script and the network jobs are never limited.
# What it does and why: Applies that allowance to a helper process, so it cannot
#   exhaust the computer.
# Files used or changed: none.
def limit_memory(megabytes):  # applies to this helper process only
    if sys.platform == "win32" or not megabytes:
        return
    with open("/proc/self/statm") as size_file:  # address space already in use
        used = int(size_file.read().split()[0]) * resource.getpagesize()
    limit = used + megabytes * 1024 * 1024
    hard = resource.getrlimit(resource.RLIMIT_AS)[1]
    if hard != resource.RLIM_INFINITY:
        limit = min(limit, hard)
    resource.setrlimit(resource.RLIMIT_AS, (limit, hard))


# Returns the current time as whole seconds since 1970.
# In more detail: Whole seconds are precise enough for the age of files and the time
#   between pushes.
def get_current_time():  # seconds since 1970
    return int(time.time())  # whole seconds


# Returns (modification time, size) without following symbolic links, or None if the
# file cannot be read. Comparing two signatures is how the script notices that a file
# changed while it was being worked on.
# What it does and why: Takes a file's time and size, used to notice changes made
#   while it is processed.
# Files used or changed: reads file details only.
def get_file_signature(path):  # (modification time, size), or None
    try:  # the file may be gone
        status = os.lstat(path)  # do not follow symbolic links
    except OSError:  # it cannot be read
        return None  # report missing
    return int(status.st_mtime), status.st_size  # time and size


# Deletes a file and does nothing if it is already gone. Other errors, such as missing
# permission, are passed on to the caller.
# What it does and why: Deletes a file if it exists.
# Files used or changed: DELETES the file it is given.
def remove_file(path):  # delete a file if it exists
    try:  # try to delete
        try:
            os.remove(path)  # remove the file
        except PermissionError:
            if sys.platform != "win32":
                raise
            os.chmod(path, 0o600)  # Windows refuses to delete read-only files
            os.remove(path)
    except FileNotFoundError:  # already gone
        pass  # nothing to do


# True when the file name ends in .pdf, in any mix of upper and lower case. Only the
# name is checked here, not the content.
# In more detail: Only the file name is looked at here; whether the content is
#   really a PDF is checked later.
def is_pdf(path):  # does the name end in .pdf?
    return path.lower().endswith(".pdf")  # ignore case


# Calculates the same CRC as the Unix cksum program. It is used to build a short, stable
# name for the single-instance lock from the repository path.
# What it does and why: Builds a stable number used to name the single-instance
#   lock.
# Files used or changed: none.
def calculate_checksum(data):  # same number as the Unix "cksum" program
    length = len(data)  # number of bytes
    length_bytes = bytearray()  # the length is part of the checksum
    while length:  # until every byte of the length is taken
        length_bytes.append(length & 0xFF)  # lowest byte first
        length >>= 8  # move to the next byte
    checksum = 0  # starting value
    for byte in data + bytes(length_bytes):  # data followed by its length
        checksum ^= byte << 24  # mix in the byte
        for _ in range(8):  # once per bit
            polynomial = (
                0x04C11DB7 if checksum & 0x80000000 else 0
            )  # apply only if the top bit is set
            checksum = ((checksum << 1) ^ polynomial) & 0xFFFFFFFF  # keep 32 bits
    return checksum ^ 0xFFFFFFFF  # final inversion


# ---------------- Options ----------------


# Explains which environment variable has a bad value, on standard error, and exits with
# code 2.
# In more detail: A wrong setting is reported before any repository file is touched,
#   so nothing needs to be undone.
def report_option_error(message):  # show a configuration mistake
    print(
        f"upload.py: {message}. Fix that environment variable and run again.",
        file=sys.stderr,
    )  # explain
    sys.exit(2)  # wrong usage


# Reads every entry of OPTION_DEFINITIONS from the environment (or takes its default),
# checks the value according to its kind, converts numbers and switches to int, and
# stores the result on the configuration object.
# What it does and why: Loads each setting from an environment variable or its
#   default and rejects invalid values before any work begins.
# Files used or changed: none.
def apply_options():  # load and check all settings
    write_log_message(
        "DEBUG",
        "Reading settings. Each one comes from an environment variable if set, otherwise from its default",
    )
    for name, default, kind, _ in OPTION_DEFINITIONS:  # every option
        value = os.environ.get(name, default)  # environment wins
        if value == "auto" and name == "REPOSITORY_DIRECTORY":  # not chosen
            value = os.getcwd()  # use the current folder
        if name == "PDF_WORKERS":
            if value == "auto":  # from CPU load and free memory, at most 8
                value = str(decide_worker_count("compression", 1024))
            if not re.fullmatch(r"[1-9][0-9]*", value):
                report_option_error(
                    f"invalid value '{value}' for {name}: expected auto or 1 or more"
                )
            value = int(value)
        if name == "PDF_MEMORY_LIMIT_MB" and not re.fullmatch(r"auto|[0-9]+", value):
            report_option_error(
                f"invalid value '{value}' for {name}: expected auto or a whole number"
            )
        if kind in ("positive", "number", "level"):  # must be a whole number
            if not re.fullmatch(r"[0-9]+", value):  # digits only
                report_option_error(
                    f"invalid value '{value}' for {name}: expected a whole number"
                )  # stop
            value = int(value)  # convert to a number
            if (kind == "positive" and value < 1) or (
                kind == "level" and value > 4
            ):  # outside the range
                report_option_error(
                    f"invalid value '{value}' for {name}: out of range"
                )  # stop
        elif kind == "boolean":  # on or off
            if value.lower() not in ("true", "false"):  # anything else
                report_option_error(
                    f"invalid value '{value}' for {name}: expected true or false"
                )  # stop
            value = value.lower() == "true"  # convert to True or False
        if name == "PDF_IMAGE_QUALITY" and value > 100:  # JPEG quality ends at 100
            report_option_error(
                f"invalid value '{value}' for {name}: out of range"
            )  # stop
        setattr(configuration, name, value)  # store the value


# Logs every setting with its current value, its default, whether it came from the
# environment and what it means.
# What it does and why: Lists every setting in use, so you can see why the script
#   behaves as it does.
# Files used or changed: none.
def log_all_options():  # show every setting
    write_log_message(
        "INFO", "===== OPTIONS (the settings used for this run) ====="
    )  # heading
    for name, default, _, description in OPTION_DEFINITIONS:  # every option
        value = getattr(configuration, name)  # value in use
        if isinstance(value, bool):
            value = str(value).lower()  # shown as true or false
        write_log_message(
            "INFO",
            f"OPTION {name}='{value}' [default '{default}'{"; from environment" if name in os.environ else ""}] {description}",
        )  # one line
    write_log_message("INFO", "===== END OF OPTIONS =====")  # closing line


# ---------------- Network work (runs in a worker process) ----------------


# Replacement for a Dulwich 1.2.22 method that only accepts SHA-1 ids. When the server
# confirms it has a commit, this walks that commit's ancestors and stops offering them,
# for SHA-1 and SHA-256 alike.
# In more detail: Without this correction, downloading into a SHA-256 repository
#   would fail inside the Git library.
def acknowledge_object(walker, sha):  # Dulwich 1.2.22 only accepts SHA-1 ids here
    ancestors = {sha}
    while walker.heads:
        walker.heads.difference_update(ancestors)
        parents = set()
        for commit_id in ancestors:
            parents.update(walker.parents.get(commit_id) or [])
            walker.parents[commit_id] = None
        if not parents:
            break
        ancestors = parents


ObjectStoreGraphWalker.ack = acknowledge_object  # fix for SHA-256 fetches


# Wraps one Paramiko channel in the small interface Dulwich expects from an SSH
# connection: read, write, can_read, stderr and close.
class SSHConnection:  # what Dulwich reads from and writes to
    def __init__(self, client, channel):
        self.client, self.channel = client, channel
        self.stream = channel.makefile("rb")
        self.read = self.stream.read
        self.stderr = channel.makefile_stderr("rb")

    def write(self, data):
        self.channel.sendall(data)
        return len(data)

    def can_read(self):
        return self.channel.recv_ready()

    def close(self):
        self.channel.close()
        self.client.close()


# Lets Dulwich open SSH connections with Paramiko, so no external ssh program is needed.
# Only host keys listed in the system's known_hosts are trusted.
class ParamikoVendor(dulwich.client.SSHVendor):  # SSH without the ssh program
    def __init__(self, ssh_settings):
        self.ssh_settings = ssh_settings

    # Connects to the server with the configured keys (and ssh-agent if enabled), starts
    # the given Git command there and returns the connection.
    def run_command(self, host, command, username=None, port=None, **unused):
        client = paramiko.SSHClient()
        client.load_system_host_keys()  # ~/.ssh/known_hosts; unknown hosts are refused
        keys = [key for key in self.ssh_settings["private_keys"] if os.path.isfile(key)]
        write_log_message(
            "DEBUG",
            f"Opening an SSH connection to {host}; private keys offered: {keys or 'none found'}. The server must already be listed in ~/.ssh/known_hosts",
        )
        client.connect(
            host,
            port=port or 22,
            username=username or self.ssh_settings["username"],
            key_filename=keys or None,
            passphrase=os.environ.get("SSH_KEY_PASSPHRASE") or None,
            allow_agent=bool(self.ssh_settings["use_agent"]),
            look_for_keys=False,
            timeout=60,
        )
        client.get_transport().set_keepalive(30)
        channel = client.get_transport().open_session()
        channel.exec_command(command if isinstance(command, str) else command.decode())
        return SSHConnection(client, channel)


# Dulwich's SSH Git client with one addition needed for SHA-256 pushes.
class SSHClient(dulwich.client.SSHGitClient):
    object_format_name = "sha1"

    # Adds the object-format=sha256 capability when the repository uses SHA-256, because
    # Dulwich does not announce it itself.
    def _negotiate_receive_pack_capabilities(self, server_capabilities):
        capabilities, agent = super()._negotiate_receive_pack_capabilities(
            server_capabilities
        )
        if self.object_format_name == "sha256":  # Dulwich does not announce it
            capabilities.add(b"object-format=sha256")
        return capabilities, agent


# Splits an ssh:// URL or the short user@host:path form into (user, host, port, path).
# Returns None for anything else.
# In more detail: Both common ways of writing an SSH address are understood;
#   anything else is rejected.
def parse_ssh_url(url):  # (user, host, port, path), or None if it is not SSH
    if url.startswith("ssh://"):
        parts = urllib.parse.urlsplit(url)
        path = parts.path[1:] if parts.path.startswith("/~") else parts.path
        return parts.username, parts.hostname, parts.port, path
    match = re.fullmatch(r"(?:([^@/]+)@)?([^/:]+):(?!//)(.+)", url)
    return (match[1], match[2], None, match[3]) if match else None


# Builds the SSH client for a remote URL and tells it which object format (SHA-1 or
# SHA-256) the local repository uses.
# In more detail: Creates the connection object used by the login test, the download
#   and the upload.
def open_remote(repository, url, ssh_settings):  # (client, path on the server)
    user, host, port, path = parse_ssh_url(url)
    client = SSHClient(
        host, port=port, username=user, vendor=ParamikoVendor(ssh_settings)
    )
    client.object_format_name = repository.object_format.name
    return client, path


# Network job: asks the server for its references to prove that login works. Returns
# "mismatch" when the server's object ids have a different length from the local ones,
# meaning the hash formats differ.
# What it does and why: Tests the login and checks that both repositories use the
#   same hash format.
# Files used or changed: reads SSH keys and .git.
def list_remote(root, url, ssh_settings):  # test the connection
    with Repo(root) as repository:
        client, path = open_remote(repository, url, ssh_settings)
        references = client.get_refs(path).refs
        local_length = len(repository.head())
        if any(sha and len(sha) != local_length for sha in references.values()):
            return "mismatch"  # one side is SHA-1 and the other SHA-256
        return "ok"


# Network job: downloads the commits of the upstream branch and moves the local tracking
# reference to them. It does not touch your files.
# What it does and why: Downloads new commits from the remote branch without
#   touching your working files.
# Files used or changed: writes Git objects and the tracking reference inside .git.
def fetch_remote(root, url, ssh_settings, merge_reference, tracking_reference):
    with Repo(root) as repository:
        client, path = open_remote(repository, url, ssh_settings)
        write_log_message(
            "DEBUG",
            f"Fetching: asking the server for commits on {merge_reference.decode()} that are not here yet",
        )
        result = client.fetch(
            path,
            repository,
            ref_prefix=[merge_reference],
            progress=log_server_progress,
        )
        repository.refs[tracking_reference] = result.refs[merge_reference]


# Network job: uploads the current commit to the upstream branch. A refusal from the
# server is raised as an error. On success the tracking reference is updated.
# What it does and why: Uploads one commit to the remote repository over SSH.
# Files used or changed: reads Git objects in .git and your SSH keys; updates the
#   tracking reference.
def push_remote(
    root, url, ssh_settings, merge_reference, tracking_reference, commit_id=None
):
    with Repo(root) as repository:
        client, path = open_remote(repository, url, ssh_settings)
        commit_id = commit_id or repository.head()
        # Dulwich 1.2.22 always writes a SHA-1 pack checksum unless told otherwise
        dulwich.client.DEFAULT_OBJECT_FORMAT = repository.object_format
        write_log_message(
            "DEBUG",
            f"Pushing: uploading commit {commit_id.decode()[:7]} to {merge_reference.decode()} ({repository.object_format.name})",
        )
        result = client.send_pack(
            path,
            lambda references: {merge_reference: commit_id},
            repository.generate_pack_data,
            progress=log_server_progress,
        )
        refused = (result.ref_status or {}).get(merge_reference)
        if refused:
            raise RuntimeError(f"push rejected: {refused}")
        repository.refs[tracking_reference] = commit_id


# ---------------- PDF work (runs in a worker process) ----------------


# Turns a library message that mentions memory or allocation into MemoryError. This
# matters because a shortage of memory must never be mistaken for a damaged file, which
# could be deleted.
# In more detail: A memory shortage says nothing about the file, so it must never
#   lead to a PDF being treated as damaged.
def stop_if_out_of_memory(message):  # running short proves nothing about the file
    if MEMORY_PATTERN.search(message):
        raise MemoryError(message)


# The visual check compares how much "ink" (darkness) each small square of a page holds.
INK_TILE = 12  # square size in pixels of the 36 dpi snapshot
INK_MINIMUM = INK_TILE * INK_TILE * 6  # differences below this are compression noise
INK_SHARE = 0.35  # a square may gain or lose at most this share of its ink


# In more detail: Comparing small squares finds missing text or pictures while
#   ignoring the slight noise that compression causes.
def count_changed_squares(old, new):  # old and new are (width, compressed gray pixels)
    if old[0] != new[0]:
        return 1
    width = old[0]
    pixels = [zlib.decompress(old[1]), zlib.decompress(new[1])]
    if len(pixels[0]) != len(pixels[1]):
        return 1
    height = len(pixels[0]) // width
    changed = 0
    for top in range(0, height, INK_TILE):
        for left in range(0, width, INK_TILE):
            ink = []
            for data in pixels:
                total = 0
                for row in range(top, min(top + INK_TILE, height)):
                    part = data[
                        row * width + left : row * width + min(left + INK_TILE, width)
                    ]
                    total += 255 * len(part) - sum(part)
                ink.append(total)
            if abs(ink[0] - ink[1]) > max(INK_MINIMUM, INK_SHARE * max(ink)):
                changed += 1
    return changed


# Records what is in a PDF: main properties, bookmarks and attachments; and for every
# page its words, pictures with position and pixel size, number of drawings, links,
# comments, form fields and a tiny grayscale snapshot. Text inside scanned pictures is
# not read.
# What it does and why: Records what a PDF contains, to compare before and after
#   compression.
# Files used or changed: reads the PDF copy.
def take_inventory(document):  # everything a person could miss after compression
    attachments = []
    for name in document.embfile_names():
        data = document.embfile_get(name)
        attachments.append((name, len(data), hashlib.sha256(data).hexdigest()))
    whole = {
        "title and other properties": {
            key: value
            for key, value in document.metadata.items()
            if value
            and key in ("title", "author", "subject", "keywords", "creationDate")
        },
        "bookmarks": [
            (level, title, page) for level, title, page in document.get_toc()
        ],
        "attached files": attachments,
    }
    pages = []
    for page in document:
        look = page.get_pixmap(dpi=36, colorspace=pymupdf.csGRAY)
        pictures = []
        for image in page.get_image_info():
            box = pymupdf.Rect(image["bbox"])
            pictures.append(
                (tuple(round(v) for v in box), image["width"], image["height"])
            )
        pages.append(
            {
                "words": dict(
                    collections.Counter(word[4] for word in page.get_text("words"))
                ),
                "pictures": sorted(pictures),
                "drawings": len(page.get_cdrawings()),
                "links": sorted(
                    str((link.get("uri"), link.get("page"), link.get("file")))
                    for link in page.get_links()
                ),
                "comments": sorted(
                    str((a.type[1], a.info.get("content"))) for a in page.annots()
                ),
                "form fields": sorted(
                    str((w.field_name, w.field_value)) for w in page.widgets()
                ),
                "look": (look.width, zlib.compress(look.samples)),
            }
        )
    return {"document": whole, "pages": pages}


# Estimates how much of the file each page uses, by adding up the stored data of every
# object the page refers to. Data shared by several pages is divided equally between
# them. Used only for the log.
# What it does and why: Estimates how much space each page uses.
# Files used or changed: reads the PDF copy.
def measure_page_bytes(document):  # per page: (stored bytes, image bytes, images)
    # A page's size is the stored data it uses: drawing instructions, images, fonts.
    # Data shared by several pages is divided equally between them.
    references, users, pages = {}, collections.Counter(), []
    for page in document:
        images = {i[0] for i in page.get_images(full=True)}
        masks = {i[1] for i in page.get_images(full=True) if i[1]}
        pending = [page.xref, *images, *masks]
        pending += [font[0] for font in page.get_fonts(full=True)]
        pending += [form[0] for form in page.get_xobjects()]
        used = set()
        while pending:  # follow every reference, but never into another page
            xref = pending.pop()
            if xref <= 0 or xref in used:
                continue
            if xref != page.xref and document.xref_get_key(xref, "Type")[1] in (
                "/Page",
                "/Pages",
            ):
                continue
            used.add(xref)
            if xref not in references:
                source = document.xref_object(xref, compressed=True)
                source = re.sub(r"/Parent \d+ 0 R", "", source)
                references[xref] = [int(n) for n in re.findall(r"(\d+) 0 R", source)]
            pending += references[xref]
        users.update(used)
        pages.append((used, images | masks, len(images)))
    lengths = {
        x: len(document.xref_stream_raw(x)) if document.xref_is_stream(x) else 0
        for x in users
    }
    return [
        (
            round(sum(lengths[x] / users[x] for x in used)),
            round(sum(lengths[x] / users[x] for x in images if x in users)),
            count,
        )
        for used, images, count in pages
    ]


# Health check run in a helper process. It opens the PDF, checks each page and then
# decodes every internal stream. verdict is 0 for good, 1 for damaged and 2 for "could
# not be checked" (for example password protected). Only a damaged verdict can lead to
# deletion. For a good file it also returns the inventory and page sizes.
# What it does and why: Checks that a PDF opens, every page parses and stored data
#   decodes, so damaged files are not uploaded.
# Files used or changed: reads a private copy or the compressed copy; changes
#   nothing.
def inspect_pdf_file(
    path, label=None
):  # verdict: 0 = valid, 1 = damaged, 2 = unchecked
    result = {
        "verdict": 2,
        "reason": "",
        "sizes": [],
        "text": [],
        "signed": False,
        "bytes": [],  # per page: (stored bytes, image bytes, image count)
    }  # default answer
    label = label or path  # name shown in the log
    write_log_message(
        "DEBUG",
        f"Checking '{label}': can it be opened, does every page parse, can all stored data be decoded",
    )
    pymupdf.TOOLS.mupdf_display_errors(False)  # do not print library errors
    pymupdf.TOOLS.reset_mupdf_warnings()  # start with no warnings
    try:  # opening may fail
        document = pymupdf.open(path, filetype="pdf")  # open as a PDF
    except pymupdf.FileDataError as error:  # not readable as a PDF
        stop_if_out_of_memory(f"{error} {pymupdf.TOOLS.mupdf_warnings(reset=False)}")
        result.update(verdict=1, reason=f"cannot be opened: {error}")  # damaged
        return result  # done
    with document:  # close it afterwards
        if document.needs_pass:  # password protected
            result["reason"] = "password protected"  # cannot be checked
            return result  # keep the file
        collected = [pymupdf.TOOLS.mupdf_warnings()]  # warnings from opening
        first_error = ""  # why the first bad page is bad
        total = document.page_count
        for number in range(total):  # every page, even after a bad one
            problems = []
            try:
                page = document[number]
                size = (round(page.rect.width), round(page.rect.height))
                page.get_displaylist()  # parse the page content
                text = "".join(page.get_text().split())  # ignore spaces and line breaks
                streams = set(page.get_contents())
                streams.update(image[0] for image in page.get_images(full=True))
                for xref in streams:  # decode this page's own data
                    document.xref_stream(xref)
                result["sizes"].append(size)
                result["text"].append(
                    (
                        len(text),
                        hashlib.sha256(text.encode("utf-8", "replace")).digest(),
                    )
                )  # character count and fingerprint
            except MemoryError:  # out of memory proves nothing
                raise
            except Exception as error:
                stop_if_out_of_memory(str(error))
                problems.append(str(error))
                first_error = first_error or f"page {number + 1}: {error}"
            warnings = pymupdf.TOOLS.mupdf_warnings()  # also clears them
            stop_if_out_of_memory(warnings)
            collected.append(warnings)
            if DAMAGE_PATTERN.search(warnings):
                problems.append("; ".join(dict.fromkeys(warnings.splitlines())))
            where = f"'{label}' page {number + 1}/{total}"
            if problems:
                # an exception means unreadable; warnings alone mean MuPDF carried on
                word = (
                    "BAD "
                    if first_error.startswith(f"page {number + 1}:")
                    else "FLAWED"
                )
                write_log_message("WARN", f"PAGE {word} {where}: {'; '.join(problems)}")
            else:
                note = (
                    f" (harmless warnings: {'; '.join(warnings.splitlines())})"
                    if warnings
                    else ""
                )
                write_log_message(
                    "INFO",
                    f"PAGE GOOD {where}: opens and parses, {size[0]}x{size[1]} pt, {len(text)} text characters{note}",
                )
        if first_error:
            result.update(verdict=1, reason=f"unreadable content: {first_error}")
            return result
        write_log_message(
            "DEBUG",
            f"All pages read; now decoding all {document.xref_length() - 1} internal objects of '{label}' (fonts, images, etc.)",
        )
        try:
            for object_number in range(1, document.xref_length()):  # every object
                if document.xref_is_stream(object_number):  # it holds data
                    document.xref_stream(object_number)  # decode the data
        except MemoryError:
            raise
        except Exception as error:  # the content is broken
            stop_if_out_of_memory(str(error))
            result.update(verdict=1, reason=f"unreadable content: {error}")
            return result
        result["signed"] = document.get_sigflags() > 0  # has a digital signature
        collected.append(pymupdf.TOOLS.mupdf_warnings())  # from the object check
        warnings = "\n".join(filter(None, collected))  # everything noticed
        stop_if_out_of_memory(warnings)
        write_log_message(
            "DEBUG",
            f"PDF library warnings for '{label}': {warnings or 'none'}",
        )
        if not result["sizes"]:  # nothing to show at all
            result.update(verdict=1, reason="no pages")  # damaged
        elif document.is_repaired or DAMAGE_PATTERN.search(warnings):
            # MuPDF reported problems but could still read every page. That is not
            # enough to delete a file: it is kept and uploaded unchanged (verdict 3).
            reason = "; ".join(dict.fromkeys(warnings.splitlines()))
            result.update(
                verdict=3, reason=reason or "the structure had to be repaired"
            )
            # which pages show nothing at all (every pixel white or nearly white)?
            result["blank"] = [
                page.number + 1
                for page in document
                if min(page.get_pixmap(dpi=36, colorspace=pymupdf.csGRAY).samples) > 250
            ]
        else:  # nothing wrong
            result["verdict"] = 0  # valid
            try:  # a failure here never marks the file as damaged
                result["content"] = take_inventory(document)
            except MemoryError:
                raise
            except Exception as error:
                stop_if_out_of_memory(str(error))
                write_log_message(
                    "WARN", f"Could not list the contents of '{label}': {error}"
                )
            try:  # only for the log, so a failure changes nothing
                result["bytes"] = measure_page_bytes(document)
            except MemoryError:
                raise
            except Exception as error:
                write_log_message(
                    "DEBUG", f"Could not measure page sizes of '{label}': {error}"
                )
    return result  # hand back the findings


BITONAL_IMAGE_DPI = 200  # target for black-and-white scans (0 = leave them alone)


# Writes a smaller copy of the whole PDF: color and gray pictures above the target
# resolution plus 10% are downsampled, very sharp black-and-white scans are reduced to
# BITONAL_IMAGE_DPI, fonts are left as they are and the file is saved with
# unused objects dropped. The source file is not changed. Known limit: a picture shared
# by several pages can be downsampled more than once.
# What it does and why: Makes a smaller copy by downsampling sharp pictures and
#   removing unused data.
# Files used or changed: reads input.pdf and writes output.pdf in .git/auto-sync-
#   tmp; your original is not touched.
def compress_pdf(source_path, output_path, dots_per_inch, quality):  # whole file
    with pymupdf.open(source_path, filetype="pdf") as document:  # open the source
        threshold = dots_per_inch + dots_per_inch // 10  # 10% above the target
        write_log_message(
            "DEBUG",
            f"Step 1/3: shrinking color and gray images sharper than {threshold} dpi down to {dots_per_inch} dpi, JPEG quality {quality}",
        )
        document.rewrite_images(
            dpi_threshold=threshold,
            dpi_target=dots_per_inch,
            quality=quality,
            bitonal=False,
        )  # shrink color and gray images
        write_log_message(
            "DEBUG", "Step 2/3: shrinking very sharp black-and-white scans"
        )
        if BITONAL_IMAGE_DPI:  # second pass for 1-bit images only
            document.rewrite_images(
                dpi_threshold=BITONAL_IMAGE_DPI + BITONAL_IMAGE_DPI // 10,
                dpi_target=BITONAL_IMAGE_DPI,
                color=False,
                gray=False,
                bitonal=True,
            )  # shrink very sharp black-and-white scans
        # Fonts are deliberately NOT trimmed (subset_fonts): that can leave the words
        # in place while the letters are no longer drawn, which gives empty pages.
        write_log_message(
            "DEBUG",
            "Step 3/3: saving a new copy without unused data, with everything deflated",
        )
        document.save(
            output_path,
            garbage=4,
            deflate=True,
            deflate_images=True,
            deflate_fonts=True,
            use_objstms=1,
        )  # drop unused data and deflate
        write_log_message(
            "DEBUG",
            f"Compressed copy written: {format_bytes(os.path.getsize(output_path))}",
        )


# ---------------- Worker processes ----------------


# Entry point of every helper process. Applies the memory limit, runs the requested
# function and sends back ("ok", result), ("error", reason) or ("killed", reason) when
# memory ran out.
# What it does and why: Runs one job in a separate process, so a crash or hang
#   cannot stop the main script.
# Files used or changed: whatever that job uses.
def execute_in_worker(
    connection, function, arguments, log_level, memory_megabytes
):  # runs inside the worker
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # the main process handles Ctrl+C
    configuration.LOG_LEVEL_NUMBER = log_level  # same level as the main process
    sys.stdout.reconfigure(errors="backslashreplace")  # odd names must not crash
    if log_level == 1:
        start_detailed_logging()
    elif log_level == 2:
        sys.addaudithook(log_system_event)
    write_log_message(
        "DEBUG",
        f"Helper process started to run {function.__name__} (a separate process, so a crash or hang cannot stop the main script)",
    )  # announce
    try:  # report every outcome
        limit_memory(memory_megabytes)
        connection.send(("ok", function(*arguments)))  # send the result
    except MemoryError:  # ran out of memory
        connection.send(("killed", "out of memory"))  # not the file's proven fault
    except Exception as error:  # the job failed
        if MEMORY_PATTERN.search(str(error)):  # library ran out
            connection.send(("killed", f"out of memory: {error}"))
            return
        connection.send(
            ("error", f"{type(error).__name__}: {error}")
        )  # send the reason
        write_log_message(
            "DEBUG",
            f"The helper process hit an error. Technical details:\n{traceback.format_exc()}",
        )
    finally:  # in every case
        connection.close()  # close the pipe


# Waits for the answer of a helper process and reports every 10 seconds that it is still
# working and how much memory it uses. Returns False when the time limit is reached.
# What it does and why: Waits for a helper process and reports that it is still
#   working.
# Files used or changed: none.
def wait_for_answer(label, receiver, worker, timeout_seconds):
    started = time.monotonic()
    while True:
        left = timeout_seconds - (time.monotonic() - started)
        if left <= 0:
            return False
        if receiver.poll(min(10, left)):
            return True
        try:
            memory = format_bytes(psutil.Process(worker.pid).memory_info().rss)
        except psutil.Error:
            memory = "unknown"
        write_log_message(
            "INFO",
            f"[{label}] still working after {int(time.monotonic() - started)}s "
            f"(process {worker.pid}, memory in use: {memory})",
        )


# Runs a function in a fresh process with a time limit, so a crash or hang in a library
# cannot take down the script. Returns (status, value), where status is ok, error,
# killed or timeout. PDF jobs also get a memory limit, and a memory failure is
# remembered for the report.
# What it does and why: Starts a helper process, enforces its time limit and
#   collects the result.
# Files used or changed: whatever that job uses.
def run_in_worker_process(
    label, timeout_seconds, function, *arguments
):  # returns (status, value)
    write_log_message(
        "DEBUG",
        f"[{label}] starting this job in a helper process; it is stopped if it takes longer than {timeout_seconds}s",
    )  # announce
    started = get_current_time()  # start time
    memory = 0  # network jobs are never limited
    if function in (inspect_pdf_file, compress_pdf):
        memory = get_memory_budget_megabytes()
        write_log_message(
            "DEBUG",
            f"[{label}] memory limit for this job: {f'{memory} MB' if memory else 'none'}",
        )
    context = multiprocessing.get_context("spawn")  # start a clean Python process
    receiver, sender = context.Pipe(duplex=False)  # one-way channel
    worker = context.Process(
        target=execute_in_worker,
        args=(sender, function, arguments, configuration.LOG_LEVEL_NUMBER, memory),
        daemon=True,
    )  # define it
    if stopping.is_set():
        raise StopSignal()
    worker.start()  # run it
    sender.close()  # this side only receives
    write_log_message(
        "DEBUG",
        f"[{label}] helper process {worker.pid} is running; waiting for its answer",
    )
    try:  # always clean up the worker
        if not wait_for_answer(label, receiver, worker, timeout_seconds):
            status, value = "timeout", "time limit reached"  # record the timeout
        else:  # an answer or a closed pipe
            try:  # reading may fail
                status, value = receiver.recv()  # read the answer
            except (EOFError, OSError):  # the pipe closed without one
                status, value = "killed", "the worker process died"  # record the crash
    finally:  # in every case
        worker.join(5)  # give it time to end
        if worker.is_alive():  # still running
            worker.kill()  # force it to stop
            worker.join()  # collect it
        receiver.close()  # close the pipe
    if stopping.is_set():  # the job was ended by the shutdown: draw no conclusions
        raise StopSignal()
    if status == "killed" and function in (inspect_pdf_file, compress_pdf):
        if memory or "out of memory" in str(value):  # remember how much it had
            thread_local.memory_failed_mb = memory or get_available_memory_megabytes()
    if status != "ok":  # something went wrong
        write_log_message(
            "WARN", f"[{label}] the job did NOT succeed ({status}): {value}"
        )  # report it
    write_log_message(
        "DEBUG",
        f"[{label}] job ended with result '{status}' after {get_current_time() - started}s",
    )  # duration
    return status, value  # result for the caller


# ---------------- Network retry ----------------


# Accepts either one key file or a folder. For a folder it returns the usual key names
# first, then any key with a matching .pub file.
# In more detail: Finds which SSH key files to offer to the server. The key contents
#   are never printed.
def find_private_keys(location):  # a key file, or the keys in a folder
    location = os.path.expanduser(location)  # expand ~
    if not os.path.isdir(location):  # a single key file
        return [location]  # use it
    usual = [
        os.path.join(location, name) for name in ("id_ed25519", "id_ecdsa", "id_rsa")
    ]  # tried first
    others = sorted(
        path[:-4] for path in glob.glob(os.path.join(glob.escape(location), "*.pub"))
    )  # any key that has a .pub file
    return [
        path for path in dict.fromkeys(usual + others) if os.path.isfile(path)
    ]  # existing files, no duplicates


# Collects the SSH settings into a plain dictionary that can be handed to a helper
# process.
# In more detail: Plain data is collected because helper processes cannot share
#   objects with the main script.
def get_ssh_settings():  # options handed to network workers
    return {  # plain data can be sent to a process
        "private_keys": (
            find_private_keys(configuration.SSH_KEY_PATH or "~/.ssh")
        ),  # keys to try
        "username": configuration.SSH_USERNAME,  # fallback user
        "use_agent": configuration.SSH_USE_AGENT,  # agent switch
    }  # end of the settings


# Returns the first waiting time between retries, never longer than the configured
# maximum.
# In more detail: The pause after the first failure, kept within the configured
#   maximum.
def get_first_retry_delay():  # first pause
    return min(
        configuration.NETWORK_RETRY_DELAY_SECONDS,
        configuration.NETWORK_RETRY_MAX_DELAY_SECONDS,
    )  # capped


# Doubles the waiting time, up to the configured maximum.
# In more detail: Each further failure doubles the pause, so an unreachable server
#   is not contacted constantly.
def get_next_retry_delay(delay):  # following pause
    return min(
        delay * 2, configuration.NETWORK_RETRY_MAX_DELAY_SECONDS
    )  # double, capped


# Logs the wait and sleeps for that long.
# What it does and why: Pauses after a failure, so a temporary problem has time to
#   clear.
# Files used or changed: none.
def wait_before_retry(delay):  # pause between attempts
    write_log_message(
        "INFO",
        f"Waiting {delay}s before trying again (the wait doubles after each failure, up to {configuration.NETWORK_RETRY_MAX_DELAY_SECONDS}s)",
    )  # announce
    if stopping.wait(delay):  # wait, but leave at once on shutdown
        raise StopSignal()


# ---------------- Extra logs ----------------


# Runs in a background thread and copies new lines from another program's log into this
# output. It reopens the file when it is replaced or truncated.
# What it does and why: Copies new lines of another program's log into this output.
# Files used or changed: reads the files named in EXTRA_LOG_FILES.
def follow_log_file(path):  # print lines added to another log
    label = os.path.basename(path)  # short name
    log_file, pending_text, first_opening = None, "", True  # reader state
    while True:  # runs until the script ends
        try:  # the file may vanish
            if log_file is None:  # not open
                log_file = open(path, errors="backslashreplace")  # open it
                if first_opening:  # at startup
                    log_file.seek(0, os.SEEK_END)  # skip old lines
            text = log_file.readline()  # read new text
            if text:  # something arrived
                pending_text += text  # collect it
                if pending_text.endswith("\n"):  # the line is complete
                    write_log_message(
                        "INFO", f"[line from {label}] {pending_text[:-1]}"
                    )  # print it
                    pending_text = ""  # start the next line
                continue  # read more
            status = os.stat(path)  # check the file on disk
            replaced = (
                status.st_ino != os.fstat(log_file.fileno()).st_ino
            )  # a new file took its name
            if replaced or status.st_size < log_file.tell():  # replaced or truncated
                log_file.close()  # close the old one
                log_file = None  # reopen next time
        except OSError:  # cannot read it now
            if log_file:  # it was open
                log_file.close()  # close it
            log_file = None  # reopen next time
        first_opening = False  # later openings start at the top
        time.sleep(1)  # wait for more text


# Starts one follow_log_file thread for every file named in EXTRA_LOG_FILES, expanding
# wildcards.
# What it does and why: Starts a reader for each extra log file you listed.
# Files used or changed: reads the files named in EXTRA_LOG_FILES.
def start_following_extra_logs():  # start one reader per file
    for pattern in configuration.EXTRA_LOG_FILES.split():  # space-separated names
        for path in sorted(glob.glob(pattern)) or [pattern]:  # expand wildcards
            write_log_message(
                "INFO",
                f"Copying new lines of another program's log into this output: {path}",
            )  # announce
            threading.Thread(
                target=follow_log_file, args=(path,), daemon=True
            ).start()  # background reader


# ---------------- Statistics ----------------


# Logs the totals since start: PDFs made smaller, kept, too large and deleted, bytes
# saved, and what was pushed.
# What it does and why: Totals what has been compressed, kept, deleted and uploaded
#   since the script started.
# Files used or changed: none.
def log_statistics():  # totals so far
    saved = runtime_state.bytes_before - runtime_state.bytes_after  # bytes saved
    percent = (
        saved * 100 // runtime_state.bytes_before
        if runtime_state.bytes_before > 0
        else 0
    )  # share saved
    uptime = (
        get_current_time() - runtime_state.started if runtime_state.started else 0
    )  # running time
    write_log_message(
        "INFO",
        f"STATS (totals since start): running for {format_duration(uptime)}, {runtime_state.cycle} check cycle(s)",
    )  # time
    write_log_message(
        "INFO",
        f"STATS: {runtime_state.compressed} PDF(s) made smaller, {runtime_state.kept} left at their original size",
    )  # PDFs
    write_log_message(
        "INFO",
        f"STATS: {runtime_state.oversized} PDF(s) too large for GitHub (not uploaded), {runtime_state.deleted} damaged PDF(s) deleted",
    )  # problems
    write_log_message(
        "INFO",
        f"STATS: PDFs took {format_bytes(runtime_state.bytes_before)} before and {format_bytes(runtime_state.bytes_after)} after compression; saved {format_bytes(saved)} ({percent}%)",
    )  # sizes
    write_log_message(
        "INFO",
        f"STATS: {runtime_state.pushes} push(es) done, {runtime_state.files_pushed} file(s) and {format_bytes(runtime_state.bytes_pushed)} uploaded",
    )  # uploads


# Every HEARTBEAT_SECONDS, logs how full the next batch is, how long since the last
# push, free disk space and the totals. The check happens once per cycle, so long jobs
# delay it.
# What it does and why: A regular sign that the script is alive, with batch size and
#   free disk space.
# Files used or changed: reads disk usage only.
def log_heartbeat_if_due(files, size, age):  # periodic sign of life
    current_time = get_current_time()  # now
    if (
        current_time - runtime_state.last_heartbeat < configuration.HEARTBEAT_SECONDS
    ):  # too early
        return  # nothing to do
    runtime_state.last_heartbeat = current_time  # restart the interval
    write_log_message(
        "INFO",
        f"HEARTBEAT (still running): next batch holds {files} of {configuration.MAX_BATCH_SIZE} files, {format_bytes(size)} of {format_bytes(configuration.MAX_BATCH_BYTES)}",
    )  # batch
    write_log_message(
        "INFO",
        f"HEARTBEAT: {format_duration(age)} since the last push; a push is forced at {format_duration(configuration.MAX_SECONDS_BETWEEN_PUSHES)}",
    )  # timer
    write_log_message(
        "INFO",
        f"HEARTBEAT: free disk space: repository {get_available_megabytes('.')} MB, temporary folder {get_available_megabytes(runtime_state.work_directory)} MB",
    )  # disk
    log_statistics()  # totals


# ---------------- Startup checks ----------------


# Walks up from a folder until it finds one that contains .git. Returns "" if there is
# none.
# In more detail: Lets the script be started from any folder inside the repository.
def find_repository_root(directory):  # folder holding .git, or "" if none
    directory = os.path.realpath(directory)
    while not os.path.exists(os.path.join(directory, ".git")):
        if directory == os.path.dirname(directory):
            return ""
        directory = os.path.dirname(directory)
    return directory


# Prevents two copies of the script from working on the same repository, using a Linux
# abstract socket named after the repository path. No lock file is created and the
# kernel releases it when the process ends.
# What it does and why: Stops a second copy of the script from working on the same
#   repository at the same time.
# Files used or changed: creates no file (on macOS it locks the repository folder).
def acquire_single_instance_lock():  # one process per repository, no lock file
    found = find_repository_root(configuration.REPOSITORY_DIRECTORY)
    target = found or configuration.REPOSITORY_DIRECTORY  # .git folder if present
    checksum = calculate_checksum(
        os.fsencode(os.path.normcase(os.path.realpath(target)))
    )
    name = f"\0auto-sync-{checksum}"  # leading NUL: Linux abstract socket, not a file
    write_log_message(
        "DEBUG",
        "Making sure no other copy of this script is already running on this repository",
    )
    if sys.platform == "win32":  # a named mutex, freed automatically when we exit
        runtime_state.lock_socket = kernel32.CreateMutexW(
            None, False, f"auto-sync-{checksum}"
        )
        if not runtime_state.lock_socket or ctypes.get_last_error() == 183:
            raise FatalError("Cannot lock; another instance is probably running.")
        return
    if not IS_LINUX:  # macOS: lock the folder itself, no file is created
        runtime_state.lock_socket = os.open(target, os.O_RDONLY)
        try:
            fcntl.flock(runtime_state.lock_socket, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise FatalError(
                f"Cannot lock; another instance is probably running: {error}"
            )
        return
    runtime_state.lock_socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:  # the kernel lets only one process bind a name
        runtime_state.lock_socket.bind(name)  # freed automatically when we exit
    except OSError as error:
        raise FatalError(f"Cannot lock; another instance is probably running: {error}")


# Opens the repository, makes its top folder the working folder and refuses to continue
# if there are unresolved conflicts, an unfinished rebase or Git LFS.
# What it does and why: Finds the repository and refuses to start if it is in an
#   unsafe state, such as an unresolved conflict.
# Files used or changed: reads .git and .gitattributes.
def enter_repository_root():  # open the repository
    root = find_repository_root(configuration.REPOSITORY_DIRECTORY)
    if not root:
        raise FatalError(
            f"'{configuration.REPOSITORY_DIRECTORY}' is not inside a Git repository."
        )
    os.chdir(root)  # paths are relative to it
    repository = Repo(root)
    runtime_state.repository = repository
    write_log_message(
        "INFO", f"Watching this repository for new, changed and deleted files: {root}"
    )
    write_log_message(
        "DEBUG", "Checking for unresolved conflicts, an unfinished rebase and Git LFS"
    )
    if repository.open_index().has_conflicts():
        raise FatalError("The repository has unresolved conflicts.")
    if any(
        os.path.isdir(os.path.join(repository.controldir(), name))
        for name in ("rebase-merge", "rebase-apply")
    ):
        raise FatalError("A rebase is unfinished; finish or abort it first.")
    try:  # the file is optional
        with open(".gitattributes", errors="replace") as attributes_file:
            if "filter=lfs" in attributes_file.read():
                raise FatalError(
                    "This repository uses Git LFS, which is not supported."
                )
    except FileNotFoundError:
        pass


# Creates .git/auto-sync-tmp, the only place for temporary files: working copies,
# compressed copies and files waiting to replace originals. Whatever an earlier run left
# there (crash, power cut, kill) is deleted first. This is safe because only one copy of
# the script runs per repository. It is on disk, not in a RAM-backed /tmp.
# What it does and why: Creates a clean scratch folder and removes leftovers from an
#   earlier run.
# Files used or changed: deletes and recreates .git/auto-sync-tmp.
def prepare_temporary_directory():
    folder = os.path.join(runtime_state.repository.controldir(), "auto-sync-tmp")
    if os.path.lexists(folder):
        write_log_message(
            "INFO", f"Removing temporary files of an earlier run: {folder}"
        )
        shutil.rmtree(folder)
    os.makedirs(folder)
    remove_file(get_memory_list_path() + ".new")  # half-written list, if any
    runtime_state.work_directory = runtime_state.staging_directory = folder
    write_log_message("INFO", f"Temporary files are kept in {folder}")


# Reads one value from the Git configuration and returns "" when it is not set.
# In more detail: Reads settings from the Git configuration without changing them.
@with_git_lock
def get_config_value(section, name):  # text from the Git configuration, or ""
    try:
        return runtime_state.repository.get_config_stack().get(section, name).decode()
    except KeyError:
        return ""


# Works out the checked-out branch, its remote, the remote branch it follows and the
# URLs. Stops with an explanation if the branch has no upstream.
# In more detail: Every upload needs to know which branch is checked out and where
#   it is sent.
@with_git_lock
def get_upstream_branch():  # current branch and where it is pushed
    references = runtime_state.repository.refs
    head = references.get_symrefs().get(b"HEAD", b"")
    if not head.startswith(b"refs/heads/") or head not in references:
        raise FatalError("Check out a branch that has at least one commit.")
    branch = head[len(b"refs/heads/") :].decode()
    remote = get_config_value((b"branch", branch.encode()), b"remote")
    merge = get_config_value((b"branch", branch.encode()), b"merge").encode()
    short = merge.removeprefix(b"refs/heads/").decode()
    tracking = f"refs/remotes/{remote}/{short}".encode()
    if not remote or not merge or tracking not in references:
        raise FatalError(
            "The current branch has no upstream. Run: git push -u origin <branch>"
        )
    return SimpleNamespace(
        branch=branch,
        remote=remote,
        merge=merge,
        tracking=tracking,
        name=f"{remote}/{short}",
        url=get_config_value((b"remote", remote.encode()), b"url"),
        push_url=get_config_value((b"remote", remote.encode()), b"pushurl"),
    )


# Counts the commits that can be reached from include but not from exclude, like git
# rev-list --count exclude..include.
# In more detail: Used to tell whether there are commits still to upload or to
#   download.
@with_git_lock
def count_commits(include, exclude):  # commits reachable from one but not the other
    walker = runtime_state.repository.get_walker(include=[include], exclude=[exclude])
    return sum(1 for _ in walker)


# Rewrites an http or https remote URL into the SSH form and leaves other URLs as they
# are. Any user name, password and port in the web URL are dropped.
# In more detail: Converts a web address into SSH form and drops any password that
#   was stored in it.
def to_ssh_url(url, username):  # http(s) URL -> SSH form; others unchanged
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https"):
        return url
    # any HTTPS user name, password and port are dropped
    return f"{username}@{parts.netloc.rsplit('@', 1)[-1].split(':')[0]}:{parts.path.strip('/')}"


# Applies to_ssh_url to the remote's url and pushurl and saves any change in the
# repository's Git configuration.
# What it does and why: Rewrites a web address for the remote into SSH form, because
#   only SSH is supported.
# Files used or changed: may change .git/config.
def convert_remote_to_ssh(remote_name):  # saved in the repository's Git config
    config = runtime_state.repository.get_config()
    section = (b"remote", remote_name.encode())
    for key in (b"url", b"pushurl"):
        try:
            url = config.get(section, key).decode()
        except KeyError:
            continue
        new_url = to_ssh_url(url, configuration.SSH_USERNAME)
        if new_url != url:
            config.set(section, key, new_url.encode())
            config.write_to_path()
            write_log_message(
                "INFO",
                f"Changed the {key.decode()} of remote '{remote_name}' from HTTPS to SSH (only SSH is supported): {new_url}",
            )


# At startup, converts the remote to SSH if needed and checks the URL and key path. It
# does not use the network; the connection is tested before the first push.
# What it does and why: Checks the remote address and SSH key path before real work
#   starts.
# Files used or changed: reads .git/config; may change it.
def verify_remote_access():  # test the login early
    write_log_message("DEBUG", "Checking the remote settings")
    remote = get_upstream_branch().remote
    convert_remote_to_ssh(remote)  # HTTPS becomes SSH
    upstream = get_upstream_branch()
    for url in filter(None, (upstream.url, upstream.push_url)):
        if not parse_ssh_url(url):
            raise FatalError(
                f"Remote '{remote}' is not SSH. "
                f"Run: git remote set-url {remote} git@HOST:USER/REPO.git"
            )  # stop without printing the URL, which may hold a password
    write_log_message("INFO", f"Pushing to branch '{upstream.name}' at {upstream.url}")
    if configuration.SSH_KEY_PATH and not os.path.exists(
        os.path.expanduser(configuration.SSH_KEY_PATH)
    ):
        raise FatalError(f"SSH_KEY_PATH '{configuration.SSH_KEY_PATH}' does not exist.")


# Stops the script when the disk of the repository or of the temporary folder has less
# than MIN_FREE_DISK_MB free.
# What it does and why: Stops the script before a full disk can damage files.
# Files used or changed: reads disk usage only.
def verify_free_disk_space():  # a full disk could damage files
    repository_free = get_available_megabytes(".")  # repository disk
    work_free = get_available_megabytes(runtime_state.work_directory)  # temporary disk
    if repository_free < configuration.MIN_FREE_DISK_MB:  # too little
        raise FatalError(
            f"Only {repository_free} MB free where the repository lives."
        )  # stop
    if work_free < configuration.MIN_FREE_DISK_MB:  # too little
        raise FatalError(
            f"Only {work_free} MB free in the temporary directory."
        )  # stop
    write_log_message(
        "DEBUG",
        f"Enough free disk space: repository {repository_free} MB, temporary folder {work_free} MB (at least {configuration.MIN_FREE_DISK_MB} MB needed)",
    )  # report


# Logs the details useful for troubleshooting: versions, user, processor cores, memory,
# branch, commit, object format and the number of pending files.
# What it does and why: Records versions, hardware and repository state for
#   troubleshooting.
# Files used or changed: reads the repository; changes nothing.
def log_environment_report():  # details for troubleshooting
    if importlib.metadata.version("dulwich") != TESTED_DULWICH_VERSION:
        write_log_message(
            "WARN",
            f"dulwich {importlib.metadata.version('dulwich')} is installed, but this script was tested with {TESTED_DULWICH_VERSION}. "
            f"If SHA-256 push or fetch fails, run: pip install dulwich=={TESTED_DULWICH_VERSION}",
        )
    try:  # the user may have no name
        user_name = getpass.getuser()
    except (KeyError, OSError):
        user_name = "unknown"
    write_log_message(
        "INFO",
        f"This script is process {os.getpid()}, run by user {user_name} on host {platform.node() or 'unknown'}",
    )  # process
    write_log_message(
        "INFO",
        f"System: {platform.system()} {platform.release()}, Python {platform.python_version()}",
    )  # system
    write_log_message(
        "INFO",
        f"Packages: dulwich {importlib.metadata.version('dulwich')}, paramiko {paramiko.__version__}, PyMuPDF {pymupdf.__version__}, psutil {psutil.__version__}",
    )  # packages
    write_log_message(
        "INFO",
        f"Computer: {get_cpu_count()} CPU core(s) usable, {get_available_memory_megabytes()} MB memory available",
    )  # hardware
    write_log_message(
        "INFO",
        f"Git: on branch {get_upstream_branch().branch}, latest commit {runtime_state.repository.head().decode()[:7]}, object format {runtime_state.repository.object_format.name} (detected automatically)",
    )
    pending = get_paths_with_status(WORKTREE_CHANGED | WORKTREE_DELETED | STAGED_ANY)
    write_log_message(
        "INFO", f"{len(pending)} file(s) are already waiting to be processed"
    )


# ---------------- Git helpers ----------------

WORKTREE_CHANGED, WORKTREE_DELETED, STAGED_PRESENT, STAGED_DELETED = 1, 2, 4, 8
STAGED_ANY = STAGED_PRESENT | STAGED_DELETED


# Asks Dulwich for the repository status and returns the paths whose state matches the
# flags (changed, deleted or staged). Folders are left out.
# What it does and why: Asks Git which files are new, changed, deleted or staged.
# Files used or changed: reads the repository.
@with_git_lock
def get_paths_with_status(flags):  # paths matching the flags
    result = porcelain.status(runtime_state.repository.path, untracked_files="all")
    found = {}
    # untracked paths come with "\\" on Windows; Git itself always uses "/"
    untracked = [os.fsdecode(p).replace(os.sep, "/") for p in result.untracked]
    for name in [os.fsdecode(path) for path in result.unstaged]:
        found[name] = WORKTREE_CHANGED if os.path.lexists(name) else WORKTREE_DELETED
    for name in untracked:
        found[name] = found.get(name, 0) | WORKTREE_CHANGED
    for kind, paths in result.staged.items():
        bit = STAGED_DELETED if kind == "delete" else STAGED_PRESENT
        for name in map(os.fsdecode, paths):
            found[name] = found.get(name, 0) | bit
    return [
        path
        for path, status in found.items()
        if status & flags and (os.path.islink(path) or not os.path.isdir(path))
    ]


# PDFs that are new, or whose content differs from what Git has. Unchanged ones are
# ignored.
# What it does and why: Lists PDFs that are new or differ from what Git has;
#   unchanged ones are ignored.
# Files used or changed: reads the repository.
@with_git_lock
def get_changed_pdfs():
    return [path for path in get_paths_with_status(WORKTREE_CHANGED) if is_pdf(path)]


# True when the path is in the Git index.
# In more detail: A tracked file is one Git already knows about, which matters for
#   deletions and ignore rules.
@with_git_lock
def is_tracked(path):  # does Git know the file?
    return os.fsencode(path) in runtime_state.repository.open_index()


# Number of files, including deletions, waiting for the next commit.
# In more detail: Used to respect the limit on how many files one commit may hold.
@with_git_lock
def count_staged_files():  # files waiting for a commit
    return len(get_paths_with_status(STAGED_ANY))  # count them


# Total size on disk of the staged files. Deleted files add nothing.
# In more detail: Used to respect the size limit of one upload.
@with_git_lock
def count_staged_bytes():  # size of staged files
    signatures = map(
        get_file_signature, get_paths_with_status(STAGED_PRESENT)
    )  # sizes from disk
    return sum(signature[1] for signature in signatures if signature)  # total


# Stages the given paths, like git add, including deletions. A failure stops the script.
# What it does and why: Marks files to go into the next commit, like git add.
# Files used or changed: changes .git/index and adds Git objects.
@with_git_lock
def stage_paths(paths, failure_message):  # like "git add", including deletions
    try:
        runtime_state.repository.get_worktree().stage(paths)
    except Exception as error:
        raise FatalError(f"{failure_message} ({error})")
    for path in paths:
        write_log_message(
            "DEBUG", f"Staged '{path}' (its current state goes into the next commit)"
        )


# Adds a rule to .git/info/exclude, which ignores files on this computer only and leaves
# .gitignore alone.
# What it does and why: Makes Git ignore a path on this computer only.
# Files used or changed: changes .git/info/exclude; your .gitignore is untouched.
@with_git_lock
def add_local_ignore_rule(rule):  # ignore without editing .gitignore
    exclude_path = os.path.join(runtime_state.repository.commondir(), "info", "exclude")
    os.makedirs(os.path.dirname(exclude_path), exist_ok=True)  # make its folder
    try:  # it may not exist yet
        with open(exclude_path, "rb") as exclude_file:  # open for reading
            content = exclude_file.read()  # current rules
    except FileNotFoundError:  # no file
        content = b""  # no rules
    encoded_rule = os.fsencode(rule)  # as bytes
    if encoded_rule in content.split(b"\n"):  # already listed
        return  # no duplicate
    with open(exclude_path, "ab") as exclude_file:  # open for appending
        if content and not content.endswith(b"\n"):  # unfinished last line
            exclude_file.write(b"\n")  # end it
        exclude_file.write(encoded_rule + b"\n")  # add the rule
    write_log_message(
        "INFO",
        f"Told Git to ignore '{rule}' on this computer only (written to .git/info/exclude)",
    )  # report


# Ignores a file that is over the size limit, escaping characters that would otherwise
# act as wildcards. The rule does not affect a file Git already tracks.
# What it does and why: Keeps a file that is too large for GitHub out of the upload.
# Files used or changed: the file stays on disk; .git/info/exclude gets a rule.
def exclude_oversized_file(path):  # GitHub would refuse it
    escaped_path = re.sub(r"([\]\[\\*?])", r"\\\1", path)  # escape wildcard characters
    escaped_path = re.sub(r" \Z", r"\\ ", escaped_path)  # escape a trailing space
    add_local_ignore_rule(f"/{escaped_path}")  # anchor at the top folder
    write_log_message(
        "WARN",
        f"'{path}' is larger than {format_bytes(configuration.GITHUB_MAX_FILE_BYTES)}, the file size limit, so it will NOT be uploaded",
    )  # report


# ---------------- Choosing files ----------------


# Looks through the running processes for one that has this file open. Processes this
# user may not inspect are skipped, so it cannot see everything.
# What it does and why: Checks whether another program is using a file.
# Files used or changed: does not read its content.
def is_open_elsewhere(path):  # is another process using the file?
    if sys.platform == "win32":  # ask to open it without sharing it with anyone
        handle = kernel32.CreateFileW(
            os.path.abspath(path), 0x80000000, 0, None, 3, 0x80, None
        )
        if handle == wintypes.HANDLE(-1).value:
            return ctypes.get_last_error() == 32  # sharing violation
        kernel32.CloseHandle(handle)
        return False
    target = os.path.realpath(path)  # full real path
    for process in psutil.process_iter():  # every process
        try:  # some cannot be inspected
            if any(
                open_file.path == target for open_file in process.open_files()
            ):  # it has the file
                return True  # in use
        except (psutil.Error, OSError):  # no access or already gone
            continue  # next process
    return False  # not in use


# A PDF is ready when it exists, has no matching .part file, has been unchanged for
# PDF_SETTLE_SECONDS and no visible process has it open.
# What it does and why: Makes sure a PDF is complete and not in use before it is
#   handled.
# Files used or changed: looks at the PDF and any matching .part file.
def is_pdf_finished_downloading(path):  # complete and unused?
    signature = get_file_signature(path)  # time and size
    if signature is None:  # gone
        write_decision_message(
            f"NOT READY '{path}': the file no longer exists"
        )  # report
        return False  # not ready
    age = get_current_time() - signature[0]  # seconds since modified
    if os.path.exists(f"{path}.part"):  # download in progress
        write_decision_message(
            f"NOT READY '{path}' (modified {age}s ago): a .part file exists, so it is still downloading"
        )  # report
        return False  # not ready
    if age < configuration.PDF_SETTLE_SECONDS:  # changed recently
        write_decision_message(
            f"NOT READY '{path}' (modified {age}s ago): it must stay unchanged for {configuration.PDF_SETTLE_SECONDS}s first"
        )  # report
        return False  # not ready
    write_log_message(
        "DEBUG",
        f"Checking that no other program still has '{path}' open (it could still be writing)",
    )
    if is_open_elsewhere(path):  # still open
        write_decision_message(
            f"NOT READY '{path}' (modified {age}s ago): another program has it open"
        )  # report
        return False  # not ready
    return True  # ready


# Returns up to limit new or changed PDFs that are ready, smallest first. Files skipped
# earlier stay skipped until they change.
# What it does and why: Picks new or changed PDFs that are ready, smallest first.
# Files used or changed: reads file sizes and times.
def list_pdfs_to_compress(limit, exclude=()):  # ready PDFs, smallest first
    candidates = []  # possible files
    current_time = get_current_time()  # now
    for path in get_changed_pdfs():  # unchanged PDFs are ignored
        if path in exclude:  # a worker has it
            continue
        signature = get_file_signature(path)  # time and size
        if signature is None:  # gone
            continue  # skip
        modified, size = signature  # split the pair
        if current_time - modified < configuration.PDF_SETTLE_SECONDS:  # too new
            write_decision_message(
                f"NOT READY '{path}': changed too recently, will look again later"
            )  # report
            continue  # skip
        if runtime_state.skipped_pdfs.get(path) == signature:  # unchanged since skipped
            continue
        write_log_message(
            "DEBUG",
            f"Found new or changed PDF '{path}': {format_bytes(size)}, last changed {current_time - modified}s ago",
        )
        candidates.append((size, os.fsencode(path), path))  # sort key and path
    approved_paths = []  # accepted files
    write_log_message(
        "DEBUG",
        f"{len(candidates)} PDF(s) could be processed; the batch has room for {limit}. Smallest go first",
    )
    for _, _, path in sorted(candidates):  # smallest first
        if len(approved_paths) >= limit:  # batch full
            break  # stop
        if is_pdf_finished_downloading(path):  # passes the checks
            write_decision_message(
                f"READY '{path}': fully downloaded and not in use"
            )  # report
            approved_paths.append(path)  # accept
    return approved_paths  # result


# Chooses the other changes to stage: non-PDF files that are new or modified, and
# deletions of any type, within the room left in the batch.
# What it does and why: Picks non-PDF changes and deletions that fit in this batch.
# Files used or changed: reads file sizes and times.
def list_other_changed_files(room_files, room_bytes):  # non-PDF changes and deletions
    paths = [
        path for path in get_paths_with_status(WORKTREE_CHANGED) if not is_pdf(path)
    ]  # changes
    paths += get_paths_with_status(WORKTREE_DELETED)  # deletions of any type
    write_log_message(
        "DEBUG",
        f"{len(paths)} other change(s) or deletion(s) found; room for {room_files} file(s) and {format_bytes(max(room_bytes, 0))}",
    )
    approved_paths = []  # accepted files
    for path in sorted(set(paths), key=os.fsencode):  # stable order
        if not os.path.lexists(path):  # missing from disk
            if not is_tracked(path):  # never known to Git
                write_decision_message(
                    f"SKIPPED '{path}': it disappeared before it could be staged"
                )  # report
            elif room_files > 0:  # deletion fits
                write_decision_message(
                    f"ACCEPTED '{path}': it was deleted, so the deletion will be committed"
                )  # report
                room_files -= 1  # use one place
                approved_paths.append(path)  # accept
            else:  # no room
                write_decision_message(
                    f"WAITING '{path}': the batch is full, so it goes in the next one"
                )  # report
            continue  # next path
        signature = get_file_signature(path)  # time and size
        if signature is None:  # gone
            continue  # skip
        modified, size = signature  # split the pair
        if get_current_time() - modified < configuration.PDF_SETTLE_SECONDS:  # too new
            write_decision_message(
                f"NOT READY '{path}': changed too recently, will look again later"
            )  # report
        elif size > configuration.GITHUB_MAX_FILE_BYTES:  # too large
            if not is_tracked(path):  # untracked files can be ignored
                exclude_oversized_file(path)  # ignore it
            write_decision_message(
                f"SKIPPED '{path}': larger than the file size limit"
            )  # report
        elif room_files <= 0 or room_bytes <= 0:  # batch full
            write_decision_message(
                f"WAITING '{path}': the batch is full, so it goes in the next one"
            )  # report
        else:  # all checks passed
            write_decision_message(
                f"ACCEPTED '{path}': it will be staged unchanged"
            )  # report
            room_files -= 1  # use one place
            room_bytes -= size  # use the space
            approved_paths.append(path)  # accept
    return approved_paths  # result


# ---------------- PDF validation and compression ----------------


# Summarises page dimensions, for example "595x842 pt x 60".
# In more detail: Makes page dimensions short enough to read in one line.
def describe_page_sizes(sizes):  # text such as "595x842 pt x 60"
    return ", ".join(
        f"{width}x{height} pt x {count}"
        for (width, height), count in collections.Counter(sizes).items()
    )  # one entry per page size


# Cheap check before the PDF library is used: the file must not be empty and must have a
# %PDF- header near the start. Returns (verdict, reason).
# What it does and why: A quick check for an empty file or a missing PDF header.
# Files used or changed: reads the first 1024 bytes.
def validate_pdf_before_opening(
    path,
):  # quick checks on the raw bytes: (verdict, reason)
    try:  # reading may fail
        if os.path.getsize(path) == 0:  # a zero-byte file is never valid
            return 1, "file is empty (0 bytes)"  # damaged
        with open(path, "rb") as pdf_file:  # read without parsing the PDF
            beginning = pdf_file.read(1024)  # the header must be near the start
    except OSError as error:  # permission or disk problem
        return 2, f"cannot be read: {error}"  # proves nothing, so keep the file
    if b"%PDF-" not in beginning:  # not a PDF at all
        return 1, "PDF header is missing"  # damaged
    return 0, ""  # go on to the full check


# Runs inspect_pdf_file in a helper process and logs the outcome. If the check itself
# fails, the verdict is 2, which never causes deletion.
# What it does and why: Reports whether a PDF is good, damaged, flawed or could not
#   be checked.
# Files used or changed: reads the copy being checked.
def validate_source_pdf(path, label):  # check and log a PDF
    status, result = run_in_worker_process(
        f"check {label}",
        configuration.PDF_TIMEOUT_SECONDS,
        inspect_pdf_file,
        path,
        label,
    )  # inspect
    if status != "ok":  # the check itself failed
        result = {
            "verdict": 2,
            "reason": result,
            "sizes": [],
            "text": [],
            "signed": False,
        }  # proves nothing
    if result["verdict"] == 1:  # damaged
        write_log_message(
            "WARN", f"DAMAGED PDF '{label}': {result['reason']}"
        )  # report
    elif result["verdict"] == 3:  # readable, but the library complained
        write_log_message(
            "WARN",
            f"FLAWED PDF '{label}': {result['reason']}. It can still be read, so it is kept",
        )
    elif result["verdict"] == 2:  # unchecked
        write_log_message(
            "WARN",
            f"COULD NOT CHECK '{label}': {result['reason']}. The file is kept, because this does not prove it is damaged",
        )  # report
    else:  # valid
        size = os.path.getsize(path)  # file size
        pages = len(result["sizes"])  # page count
        write_log_message(
            "INFO",
            f"GOOD PDF '{label}': all checks passed. File {format_bytes(size)}, {pages} page(s), average {format_bytes(size // pages)} per page, page sizes: {describe_page_sizes(result['sizes'])}",
        )  # report
    return result  # findings


# Deals with a PDF that failed a check. Unchecked files are kept and skipped. Damaged
# files are deleted when DELETE_INVALID_PDFS is true, unless they are links, changed or in
# use.
# What it does and why: Decides what happens to a PDF that failed its check: keep
#   and skip it, or delete it if proven damaged.
# Files used or changed: MAY DELETE the damaged PDF from disk when
#   DELETE_INVALID_PDFS is true.
def handle_invalid_pdf(path, signature, verdict):  # delete or skip a bad PDF
    if verdict == 2:  # could not be checked, for example too little memory
        runtime_state.skipped_pdfs[path] = signature
        write_log_message(
            "WARN",
            f"NOT UPLOADED '{path}': it could not be checked (see the reason above). It is kept and retried after a restart or when it changes",
        )
        return
    if (
        verdict != 1  # not proven damaged
        or not configuration.DELETE_INVALID_PDFS  # deletion is off
        or os.path.islink(path)  # never delete a link
    ):
        runtime_state.skipped_pdfs[path] = signature  # leave it until it changes
        write_log_message(
            "WARN",
            f"Left bad PDF '{path}' in place (not proven damaged, deletion switched off, or it is a link). It is ignored until it changes",
        )  # report
        return  # keep the file
    if get_file_signature(path) != signature or not is_pdf_finished_downloading(path):
        return  # changed or in use; check again later
    try:  # deletion may fail
        remove_file(path)  # delete
    except OSError as error:  # failure
        raise FatalError(f"Failed to delete '{path}': {error}.")  # stop
    with git_lock:
        runtime_state.deleted += 1  # count it
    write_log_message(
        "WARN", f"DELETED damaged PDF '{path}' from disk (DELETE_INVALID_PDFS=true)"
    )  # report


# Compares the number of text characters and a fingerprint of the text on every page,
# before and after compression. Spaces and line breaks are ignored.
# What it does and why: Confirms that no page lost or changed text during
#   compression.
# Files used or changed: uses results already read.
def compare_page_text(before, after, label):  # True if every page kept its text
    changed = 0
    for number, (old, new) in enumerate(zip(before, after), 1):
        if old == new:
            verdict = "kept"
        else:
            verdict = "LOST" if new[0] < old[0] else "CHANGED"
            changed += 1
        write_log_message(
            "INFO" if old == new else "WARN",
            f"TEXT '{label}' page {number}: {old[0]} -> {new[0]} characters ({verdict})",
        )
    write_log_message(
        "INFO",
        f"TEXT TOTAL '{label}': {sum(c for c, _ in before)} -> "
        f"{sum(c for c, _ in after)} characters, {changed} page(s) differ",
    )
    return len(before) == len(after) and not changed


# Logs each page's estimated size before and after compression, then how the whole file
# splits into page data and everything else.
# What it does and why: Shows where space was saved, page by page.
# Files used or changed: uses results already read.
def log_page_sizes(label, before, after, original_size, new_size, used):
    if not before or len(before) != len(after):
        write_log_message("INFO", f"Page sizes of '{label}' could not be measured")
        return
    note = "" if used else " (the copy is NOT used; shown for information)"
    for number, (old, new) in enumerate(zip(before, after), 1):
        change = old[0] - new[0]
        if change > 0:
            result = f"saved {format_bytes(change)} ({change * 100 // old[0]}%)"
        elif change < 0:
            result = f"grew by {format_bytes(-change)}"
        else:
            result = "no change"
        write_log_message(
            "INFO",
            f"PAGE SIZE '{label}' page {number}/{len(before)}: before {format_bytes(old[0])} "
            f"(images {format_bytes(old[1])}, {old[2]} image(s)) -> after {format_bytes(new[0])} "
            f"(images {format_bytes(new[1])}, {new[2]} image(s)): {result}{note}",
        )
    for name, pages, total in (
        ("before", before, original_size),
        ("after", after, new_size),
    ):
        on_pages = sum(page[0] for page in pages)
        write_log_message(
            "INFO",
            f"SIZE BREAKDOWN '{label}' {name}: file {format_bytes(total)} = pages {format_bytes(on_pages)} "
            f"+ file structure and other data {format_bytes(max(total - on_pages, 0))}",
        )


# Logs what was found inside a PDF before compression.
# What it does and why: Lists what was found inside a PDF before compression.
# Files used or changed: uses results already read.
def log_inventory(label, content):  # what is inside, before compression
    for name, value in content["document"].items():
        write_log_message("INFO", f"CONTENT '{label}' {name}: {value or 'none'}")
    for number, page in enumerate(content["pages"], 1):
        pictures = ", ".join(f"{w}x{h} px" for _, w, h in page["pictures"])
        write_log_message(
            "INFO",
            f"CONTENT '{label}' page {number}: {sum(page['words'].values())} word(s), "
            f"{len(page['pictures'])} picture(s){f' ({pictures})' if pictures else ''}, "
            f"{page['drawings']} drawing(s), {len(page['links'])} link(s), "
            f"{len(page['comments'])} comment(s), {len(page['form fields'])} form field(s)",
        )


# Compares the two inventories. Any difference in words, picture count or position,
# drawing count, links, comments, form fields, listed properties, bookmarks or
# attachments fails, as does a visible change in the snapshot. It cannot detect slight
# blurring.
# What it does and why: Confirms words, pictures, links, forms, bookmarks and
#   appearance still match.
# Files used or changed: uses results already read.
def compare_content(before, after, label):  # True if nothing is missing or changed
    if not before or not after or len(before["pages"]) != len(after["pages"]):
        write_log_message(
            "WARN", f"VERIFY '{label}': the contents could not be compared"
        )
        return False
    problems = []
    for name, value in before["document"].items():
        if after["document"][name] != value:
            problems.append(f"{name} changed: {value} -> {after['document'][name]}")
    for number, (old, new) in enumerate(zip(before["pages"], after["pages"]), 1):
        found = []
        if old["words"] != new["words"]:
            missing = collections.Counter(old["words"]) - collections.Counter(
                new["words"]
            )
            found.append(
                f"words differ ({sum(missing.values())} missing, for example {list(missing)[:5]})"
            )
        if [p[0] for p in old["pictures"]] != [p[0] for p in new["pictures"]]:
            found.append(
                f"pictures: {len(old['pictures'])} before, {len(new['pictures'])} after, or moved"
            )
        for name in ("drawings", "links", "comments", "form fields"):
            if old[name] != new[name]:
                found.append(f"{name} changed")
        squares = count_changed_squares(old["look"], new["look"])
        if squares:
            found.append(
                f"the page looks different in {squares} place(s), for example blank text or a missing picture"
            )
        if found:
            problems.append(f"page {number}: {'; '.join(found)}")
        else:
            write_log_message(
                "INFO",
                f"VERIFY '{label}' page {number}: OK, words, pictures, drawings, links, comments, form fields and appearance match",
            )
    for problem in problems:
        write_log_message("WARN", f"VERIFY FAILED '{label}': {problem}")
    if not problems:
        write_log_message(
            "INFO",
            f"VERIFY '{label}': everything checked is still there, including title and bookmarks",
        )
    return not problems


# Makes and checks a compressed copy, retrying after failures. Returns 0 for a good
# copy, 1 when every attempt gave a bad copy, 2 when time or memory ran out, and 3 when
# the copy lost or changed content, so the original must be used.
# What it does and why: Tries compression several times and accepts only a copy that
#   passes every check.
# Files used or changed: writes and removes output.pdf in .git/auto-sync-tmp.
def compress_with_retries(source_path, output_path, source, label):  # 0, 1, 2 or 3
    stopped = False  # True once any attempt ran out of time or memory
    delay = get_first_retry_delay()
    for attempt in range(1, configuration.MAX_COMPRESSION_ATTEMPTS + 1):
        remove_file(output_path)  # remove a previous copy
        status, _ = run_in_worker_process(
            f"compress {label}",
            configuration.COMPRESSION_TIMEOUT_SECONDS,
            compress_pdf,
            source_path,
            output_path,
            configuration.PDF_IMAGE_DPI,
            configuration.PDF_IMAGE_QUALITY,
        )  # compress in a worker
        if status == "ok":
            log_step(label, "verifying the smaller copy of")
            copy = validate_source_pdf(output_path, f"{label} compressed")
            if copy["verdict"] == 0 and copy["sizes"] == source["sizes"]:
                source["copy_bytes"] = copy["bytes"]  # for the size report
                same_text = compare_page_text(source["text"], copy["text"], label)
                same_content = compare_content(
                    source.get("content"), copy.get("content"), label
                )
                if same_text and same_content:
                    return 0  # good copy
                new_size = os.path.getsize(output_path)
                log_page_sizes(
                    label,
                    source["bytes"],
                    copy["bytes"],
                    os.path.getsize(source_path),
                    new_size,
                    False,
                )
                remove_file(output_path)
                return 3  # text differs; repeating would give the same result
            stopped |= copy["verdict"] == 2  # the check itself could not finish
        else:
            stopped |= status in ("timeout", "killed")
        write_log_message(
            "WARN",
            f"Compression attempt {attempt} of {configuration.MAX_COMPRESSION_ATTEMPTS} gave no usable copy of '{label}' (failed, damaged, or page sizes differ)",
        )  # report
        if attempt < configuration.MAX_COMPRESSION_ATTEMPTS:
            wait_before_retry(delay)  # memory may be free again later
            delay = get_next_retry_delay(delay)
    remove_file(output_path)  # leave no bad copy
    return 2 if stopped else 1  # only clearly bad copies count against the file


# Waits until a file or folder is really written to the disk.
# What it does and why: Waits until data is safely on the disk before relying on it.
# Files used or changed: the file or folder given.
def flush_to_disk(path):
    if sys.platform == "win32":
        if os.path.isdir(path):
            return  # Windows cannot flush a folder
        handle = os.open(path, os.O_RDWR)  # flushing needs write access
    else:
        handle = os.open(path, os.O_RDONLY)
    try:
        os.fsync(handle)
    finally:
        os.close(handle)


# Copies the compressed file next to the repository data, verifies the copy byte by
# byte, confirms the original is unchanged and then renames the copy over it. On the
# same filesystem the rename is a single step, so a crash leaves either the old or the
# new file.
# What it does and why: Swaps your original PDF for the checked smaller copy.
# Files used or changed: REPLACES the original PDF through a temporary file in
#   .git/auto-sync-tmp.
def replace_original_atomically(
    compressed_path, target_path, expected_signature
):  # one rename
    staging_path = ""  # not created yet
    log_step(target_path, "replacing the original of")
    try:  # leave the original alone on errors
        handle, staging_path = tempfile.mkstemp(
            prefix="replace.", dir=runtime_state.staging_directory
        )  # new file
        os.close(handle)  # only the name is needed
        if (
            os.stat(runtime_state.staging_directory).st_dev
            != os.lstat(target_path).st_dev
        ):  # other disk
            write_log_message(
                "WARN",
                f"'{target_path}' is on another disk than .git, so replacing it is not done in one safe step",
            )  # warn
        write_log_message(
            "DEBUG",
            f"Copying the compressed PDF to {staging_path} and comparing it byte by byte before using it",
        )
        shutil.copyfile(compressed_path, staging_path)  # copy the content
        if sys.platform != "win32":  # a read-only copy could not be flushed there
            shutil.copymode(target_path, staging_path)  # copy the permissions
        if not filecmp.cmp(compressed_path, staging_path, shallow=False):
            write_log_message(
                "WARN",
                f"NOT REPLACED '{target_path}': the staged copy differs from the compressed file",
            )
            return False  # keep the original
        if get_file_signature(target_path) != expected_signature:  # original changed
            write_log_message(
                "WARN",
                f"NOT REPLACED '{target_path}': the original changed while it was being compressed",
            )  # report
            return False  # keep it
        write_log_message(
            "DEBUG", f"Replacing {target_path} with the checked, smaller copy"
        )
        flush_to_disk(staging_path)  # the data must be on disk before the rename
        if os.stat(staging_path).st_dev == os.lstat(target_path).st_dev:
            os.replace(staging_path, target_path)  # rename over the original
        else:  # another disk: not a single step (warned above)
            shutil.move(staging_path, target_path)
        flush_to_disk(os.path.dirname(target_path) or ".")  # and so must the rename
        return True  # replaced
    except OSError as error:  # file system failure
        write_log_message(
            "WARN", f"NOT REPLACED '{target_path}', original left untouched: {error}"
        )  # report
        return False  # original untouched
    finally:  # in every case
        if staging_path:  # a file was created
            remove_file(staging_path)  # remove any leftover


# Compresses a blank one-page PDF. If even that fails, the library or system is at fault
# and the script stops before deleting anything.
# What it does and why: Tries a blank PDF to see whether the library itself is
#   broken before blaming your file.
# Files used or changed: creates and removes temporary files.
def test_compressor():  # prove the library works before deleting
    write_log_message(
        "DEBUG",
        "A PDF failed to compress several times. Testing the compressor on a blank PDF before blaming the file",
    )
    with tempfile.TemporaryDirectory(dir=runtime_state.work_directory) as folder:
        compress_blank_pdf(folder)


# In more detail: A blank page is the simplest possible input, so a failure here
#   points at the library and not at your files.
def compress_blank_pdf(folder):
    source_path = os.path.join(folder, "selftest.pdf")
    with git_lock, pymupdf.open() as document:  # PyMuPDF is not thread safe
        document.new_page()  # one blank page
        document.save(source_path)  # write it
    status, _ = run_in_worker_process(
        "self test",
        configuration.PDF_TIMEOUT_SECONDS,
        compress_pdf,
        source_path,
        source_path + ".out",
        configuration.PDF_IMAGE_DPI,
        configuration.PDF_IMAGE_QUALITY,
    )  # compress it
    if status != "ok":  # even this failed
        raise FatalError("PyMuPDF itself is failing; no PDF was deleted.")  # stop


# The full treatment of one PDF: quick check, private copy, health check, inventory,
# compression, verification, replacement and staging. It decides whether the file is
# compressed, kept as it is, skipped or deleted. A failed compression never deletes a
# file while a memory limit is active.
# What it does and why: Gives one PDF its own scratch folder and removes it
#   afterwards.
# Files used or changed: a folder in .git/auto-sync-tmp.
def compress_and_stage_pdf(path, position):  # process one PDF
    with tempfile.TemporaryDirectory(dir=runtime_state.work_directory) as folder:
        process_pdf_in_folder(path, position, folder)  # the folder is then removed


# What it does and why: Takes one PDF through checking, compression, verification
#   and staging.
# Files used or changed: reads your PDF; may replace or delete it; stages it in
#   .git/index.
def process_pdf_in_folder(path, position, job_directory):
    input_path = os.path.join(job_directory, "input.pdf")  # private copy
    output_path = os.path.join(job_directory, "output.pdf")  # result
    signature = get_file_signature(path)  # state before work
    original_size = signature[1]  # size before
    write_log_message(
        "INFO",
        f"===== PDF {position} '{path}' ({format_bytes(original_size)}): check, compress, check the copy, replace, stage =====",
    )  # announce
    verdict, reason = validate_pdf_before_opening(path)  # quick check
    if verdict != 0:  # failed
        write_log_message("WARN", f"Quick check of '{path}' failed: {reason}")  # report
        handle_invalid_pdf(path, signature, verdict)  # delete or skip
        return  # never open it
    try:  # always remove the temporary files
        write_log_message(
            "DEBUG",
            f"Making a private copy of '{path}' to work on; the original is not touched yet",
        )
        log_step(path, "copying")
        shutil.copyfile(path, input_path)  # never read the live file
        if (
            not filecmp.cmp(path, input_path, shallow=False)
            or get_file_signature(path) != signature
        ):
            write_log_message(
                "WARN", f"'{path}' changed while being copied; it will be handled later"
            )
            return
        log_step(path, "checking for damage")
        source = validate_source_pdf(input_path, path)  # full check
        if source["verdict"] == 3:  # keep the exact original: no compression
            if get_file_signature(path) != signature:
                return  # changed meanwhile; look again later
            if original_size > configuration.GITHUB_MAX_FILE_BYTES:
                exclude_oversized_file(path)
                with git_lock:
                    runtime_state.oversized += 1
                runtime_state.skipped_pdfs[path] = signature
                return
            if source.get("blank"):  # probably a broken download: keep, do not upload
                runtime_state.skipped_pdfs[path] = signature
                write_log_message(
                    "WARN",
                    f"NOT UPLOADED '{path}': it has errors and empty page(s) {source['blank'][:20]}. "
                    "It is kept on disk; download it again",
                )
                return
            with git_lock:
                runtime_state.kept += 1
            with git_lock:
                runtime_state.bytes_before += original_size
            with git_lock:
                runtime_state.bytes_after += original_size
            write_log_message("INFO", f"KEPT ORIGINAL '{path}': uploading it unchanged")
            stage_paths([path], f"Failed to stage '{path}'.")
            return
        if source["verdict"] != 0:  # not usable
            handle_invalid_pdf(path, signature, source["verdict"])  # delete or skip
            return
        final_size = original_size  # unless replaced
        if source["signed"]:  # compressed like any other PDF
            write_log_message(
                "WARN",
                f"'{path}' is digitally signed; compressing it makes the signature invalid",
            )
        if "content" in source:
            log_inventory(path, source["content"])
        log_step(path, "compressing")
        result = compress_with_retries(input_path, output_path, source, path)
        if get_file_signature(path) != signature:  # changed meanwhile
            write_log_message(
                "WARN",
                f"'{path}' changed while being processed; it will be handled again later",
            )
            return
        if result == 1 and (get_memory_budget_megabytes() or not IS_LINUX):
            write_log_message(
                "WARN",
                f"'{path}': the failure may be caused by a lack of memory. The file is NOT deleted",
            )
            result = 2
        if result == 1:  # bad on every attempt
            verify_free_disk_space()  # a full disk must not cause deletion
            test_compressor()  # nor a broken library
            handle_invalid_pdf(path, signature, 1)  # give up on this PDF
            return
        if result == 2:  # out of time or memory: do not upload it uncompressed
            runtime_state.skipped_pdfs[path] = signature  # retried after restart
            write_log_message(
                "WARN",
                f"NOT UPLOADED '{path}': compression did not succeed within the time and memory limits. It is retried after a restart or when the file changes",
            )
            return
        compressed = get_file_signature(output_path) if result == 0 else None
        if "copy_bytes" in source and result in (0, 3):
            copy_signature = get_file_signature(output_path)
            if copy_signature:  # result 3 has already removed the copy
                new_size = copy_signature[1]
                log_page_sizes(
                    path,
                    source["bytes"],
                    source["copy_bytes"],
                    original_size,
                    new_size,
                    result == 0 and new_size < original_size,
                )
        if result == 3:  # the original is uploaded so no text is lost
            write_log_message(
                "WARN",
                f"KEPT ORIGINAL '{path}': compression would have changed or lost something (see the lines above), so the original is uploaded",
            )
        elif compressed[1] >= original_size:  # no usable gain
            write_log_message(
                "INFO",
                f"KEPT ORIGINAL '{path}': the compressed copy ({format_bytes(compressed[1])}) is not smaller",
            )
        elif replace_original_atomically(output_path, path, signature):
            final_size = compressed[1]  # new size
            with git_lock:
                runtime_state.compressed += 1  # count it
            write_log_message(
                "INFO",
                f"COMPRESSED '{path}': {format_bytes(original_size)} -> {format_bytes(final_size)}, saved {format_bytes(original_size - final_size)} ({(original_size - final_size) * 100 // original_size}%)",
            )
        else:  # replacement failed; try again later
            return
    finally:
        remove_file(input_path)  # free the space as soon as possible
        remove_file(output_path)
    with git_lock:
        runtime_state.kept += final_size == original_size  # count unchanged files
    with git_lock:
        runtime_state.bytes_before += original_size  # totals
    with git_lock:
        runtime_state.bytes_after += final_size
    if final_size > configuration.GITHUB_MAX_FILE_BYTES:  # too large to upload
        exclude_oversized_file(path)  # ignore it
        with git_lock:
            runtime_state.oversized += 1  # count it
        runtime_state.skipped_pdfs[path] = get_file_signature(path)  # leave it
        return
    stage_paths([path], f"Failed to stage '{path}'.")  # mark as processed


# ---------------- PDFs that need more memory ----------------


# Location of the saved list, inside the Git folder so that it is never committed.
# In more detail: The list lives inside .git, so it is never committed or uploaded.
def get_memory_list_path():  # inside .git, so it is never committed
    return os.path.join(runtime_state.repository.controldir(), "auto-sync-memory.json")


# Reads the saved list of PDFs that need more memory. A missing or unreadable file gives
# an empty list.
# What it does and why: Reads which PDFs earlier needed more memory.
# Files used or changed: reads .git/auto-sync-memory.json.
def load_memory_list():  # path -> {"tried_mb", "bytes"}
    try:
        with open(get_memory_list_path()) as list_file:
            return json.load(list_file)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        write_log_message("WARN", f"Cannot read the saved memory list: {error}")
        return {}


# Writes the list to a new file and renames it over the old one. A failure is only
# logged.
# What it does and why: Saves which PDFs need more memory, for the next run.
# Files used or changed: writes .git/auto-sync-memory.json.
def save_memory_list(entries):  # a failure only affects this report
    temporary_path = get_memory_list_path() + ".new"
    try:
        with open(temporary_path, "w") as list_file:
            json.dump(entries, list_file, indent=2)
        os.replace(temporary_path, get_memory_list_path())
    except OSError as error:
        write_log_message("WARN", f"Cannot save the memory list: {error}")


# Builds the log text for one entry. The limit that failed is a lower bound, and the
# suggested value is simply double it.
# In more detail: The suggested limit is only a starting point, because the true
#   need is unknown.
def describe_memory_need(path, entry):
    tried = entry["tried_mb"]
    return (
        f"'{path}' ({format_bytes(entry['bytes'])}): needs MORE than {tried} MB for one PDF job. "
        f"The exact amount is unknown; try PDF_MEMORY_LIMIT_MB={tried * 2}"
    )


# After one PDF has been processed, adds it to the list if it was skipped for lack of
# memory, or removes it once it succeeds.
# What it does and why: Adds or removes a PDF from the needs-more-memory list.
# Files used or changed: reads and writes .git/auto-sync-memory.json.
@with_git_lock
def update_memory_list(path):  # after one PDF was processed
    entries = load_memory_list()
    signature = get_file_signature(path)
    if (
        thread_local.memory_failed_mb is not None
        and path in runtime_state.skipped_pdfs
        and signature
    ):
        tried = thread_local.memory_failed_mb
        tried = max(tried, entries.get(path, {}).get("tried_mb", 0))
        entries[path] = {"tried_mb": tried, "bytes": signature[1]}
        write_log_message(
            "WARN", f"NEEDS MORE MEMORY: {describe_memory_need(path, entries[path])}"
        )
    elif path not in runtime_state.skipped_pdfs and path in entries:
        del entries[path]  # it was processed this time
        write_log_message(
            "INFO", f"'{path}' was processed; removed from the needs-more-memory list"
        )
    else:
        return
    save_memory_list(entries)


# Shows the list at every start and forgets entries whose files no longer exist.
# What it does and why: Shows PDFs still waiting for more memory.
# Files used or changed: reads and may rewrite .git/auto-sync-memory.json.
def log_memory_list():  # shown at every start
    saved = load_memory_list()
    entries = {path: entry for path, entry in saved.items() if os.path.isfile(path)}
    if entries != saved:  # forget files that are gone
        save_memory_list(entries)
    write_log_message("INFO", "===== PDFs THAT NEED MORE MEMORY =====")
    if not entries:
        write_log_message("INFO", "None recorded")
    else:
        budget = get_memory_budget_megabytes()
        write_log_message(
            "WARN",
            f"{len(entries)} PDF(s) are NOT uploaded yet. Each PDF job may now use: {f'{budget} MB' if budget else 'no limit'}. They are tried again in this run",
        )
        for path, entry in sorted(entries.items()):
            write_log_message("WARN", describe_memory_need(path, entry))
    write_log_message("INFO", "===== END OF LIST =====")


# Prepares one scan worker: Ctrl+C is left to the main process.
# In more detail: Prepares a helper process of the empty-page check.
def start_blank_worker():
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    sys.stdout.reconfigure(errors="backslashreplace")
    pymupdf.TOOLS.mupdf_display_errors(False)


# Draws every page of one PDF. Returns (path, empty page numbers, error text).
# What it does and why: Looks for pages with nothing visible in one PDF.
# Files used or changed: reads that PDF only.
def find_blank_pages(path):
    try:
        with pymupdf.open(path, filetype="pdf") as document:
            blank = [
                page.number + 1
                for page in document
                if min(page.get_pixmap(dpi=36, colorspace=pymupdf.csGRAY).samples)
                > 250  # every pixel is white or nearly white
            ]
        return path, blank, ""
    except MemoryError:
        return path, None, "not enough memory"
    except Exception as error:
        return path, None, f"cannot be read: {error}"
    finally:
        pymupdf.TOOLS.store_shrink(100)  # free the library's cache


# Checks new and changed PDFs for empty pages, several at once. Results are saved in .git, so
# later starts skip unchanged files. It only reports.
# What it does and why: Draws every page of new or changed PDFs and reports empty
#   ones; it only reports.
# Files used or changed: reads those PDFs; writes .git/auto-sync-blank.json.
def scan_for_blank_pages(root):
    cache_path = os.path.join(
        runtime_state.repository.controldir(), "auto-sync-blank.json"
    )
    try:
        with open(cache_path) as cache_file:
            old = json.load(cache_file)
    except (OSError, ValueError):
        old = {}
    cache, pending, signatures = {}, [], {}
    found = 0

    def report(path, blank):
        write_log_message(
            "WARN",
            f"BLANK PAGES '{os.path.relpath(path, root)}': {len(blank)} empty page(s): {blank[:20]}",
        )

    for name in sorted(get_changed_pdfs()):  # unchanged PDFs are not checked
        path = os.path.join(root, name)
        signature = get_file_signature(path)
        if signature is None:
            continue
        signatures[path] = list(signature)
        entry = old.get(name)
        if entry and entry[0] == list(signature):  # unchanged since last check
            cache[name] = entry
            if entry[1]:
                found += 1
                report(path, entry[1])
        else:
            pending.append(path)

    def save():
        try:
            with open(cache_path + ".new", "w") as cache_file:
                json.dump(cache, cache_file)
            os.replace(cache_path + ".new", cache_path)
        except OSError as error:
            write_log_message("WARN", f"Cannot save the blank page results: {error}")

    write_log_message(
        "INFO",
        f"Blank page check: {len(pending)} PDF(s) to look at, {len(cache)} already known",
    )
    if pending:
        workers = min(decide_worker_count("blank page check", 512), len(pending))
        # largest first, so one big file does not run alone at the end
        pending.sort(key=lambda path: signatures[path][1], reverse=True)
        context = multiprocessing.get_context("spawn")
        with context.Pool(workers, start_blank_worker, maxtasksperchild=20) as pool:
            results = pool.imap_unordered(find_blank_pages, pending)
            try:
                for done in range(1, len(pending) + 1):
                    deadline = time.monotonic() + 1800
                    while True:  # short waits, so Ctrl+C also works on Windows
                        try:
                            path, blank, error = results.next(timeout=1)
                            break
                        except multiprocessing.TimeoutError:
                            if time.monotonic() > deadline:
                                raise
                    shown = os.path.relpath(path, root)
                    write_log_message(
                        "INFO", f"BLANK CHECK {done}/{len(pending)} done: '{shown}'"
                    )
                    if blank is None:
                        write_log_message("WARN", f"BLANK CHECK '{shown}': {error}")
                        continue
                    cache[shown] = [signatures[path], blank]
                    if blank:
                        found += 1
                        report(path, blank)
                    if done % 10 == 0:
                        save()
            except multiprocessing.TimeoutError:
                write_log_message(
                    "WARN",
                    "Blank page check: no result for 30 minutes; skipping the rest",
                )
            finally:
                save()  # keeps progress, also after Ctrl+C
    write_log_message(
        "INFO",
        f"Blank page check done: {len(signatures)} PDF(s), {found} with empty pages",
    )


# ---------------- Commit and push ----------------


# Returns the staged file count, staged bytes and seconds since the last push.
# In more detail: The three figures that decide when to commit: file count, size and
#   time.
def get_batch_figures():  # (staged files, staged bytes, seconds since last push)
    return (
        count_staged_files(),
        count_staged_bytes(),
        get_current_time() - runtime_state.last_push,
    )


# True as soon as any one push limit is reached: number of files, size or time.
# What it does and why: Decides whether the file count, size or time limit means it
#   is time to commit.
# Files used or changed: none.
def is_batch_ready(files, size, age):  # has a push limit been reached?
    if (
        files < configuration.MAX_BATCH_SIZE
        and size < configuration.MAX_BATCH_BYTES
        and age < configuration.MAX_SECONDS_BETWEEN_PUSHES
    ):
        write_log_message(
            "DEBUG",
            f"Not pushing yet: {files}/{configuration.MAX_BATCH_SIZE} file(s), {format_bytes(size)}/{format_bytes(configuration.MAX_BATCH_BYTES)}, "
            f"{age}/{configuration.MAX_SECONDS_BETWEEN_PUSHES}s since last push; any one limit starts a push",
        )
        return False  # wait
    write_log_message(
        "INFO",
        f"Time to push: {files} file(s) (limit {configuration.MAX_BATCH_SIZE}), {format_bytes(size)} (limit {format_bytes(configuration.MAX_BATCH_BYTES)}), {format_duration(age)} since last push (limit {format_duration(configuration.MAX_SECONDS_BETWEEN_PUSHES)})",
    )
    return True


# Stages the other changes that fit in the current batch.
# What it does and why: Stages non-PDF changes and deletions as they are.
# Files used or changed: changes .git/index.
@with_git_lock
def stage_other_changed_files():  # stage everything else
    room = configuration.MAX_BATCH_SIZE - count_staged_files() - len(jobs)
    if room <= 0:  # batch full
        return  # nothing to do
    paths = list_other_changed_files(
        room, configuration.MAX_BATCH_BYTES - count_staged_bytes()
    )  # choose
    if not paths:  # none
        return  # nothing to do
    write_log_message(
        "INFO", f"Staging {len(paths)} non-PDF change(s) and deletion(s)"
    )  # announce
    stage_paths(paths, "Failed to stage additional files.")  # stage them


# Makes sure commits can be signed with a name and email, before any slow work starts.
# For each of the two: a GIT_USER_NAME / GIT_USER_EMAIL environment variable wins;
# otherwise the value already in the Git configuration; otherwise the built-in default;
# and if that is empty, the script asks in the terminal. New values are saved in this repository's .git/config only, so the global
# Git settings stay as they are. Without a terminal (for example as a service) there
# is nobody to ask, so the script stops and names the variable to set.
# What it does and why: Makes sure commits have an author name and email.
# Files used or changed: may change .git/config.
def ensure_identity():
    for key, variable, question in (
        ("name", "GIT_USER_NAME", "Your name for Git commits: "),
        ("email", "GIT_USER_EMAIL", "Your email for Git commits: "),
    ):
        value = getattr(configuration, variable).strip()
        # A variable you set wins. The built-in default is used only when Git has
        # no value of its own, so nobody's existing identity is replaced by it.
        if variable not in os.environ and get_config_value((b"user",), key.encode()):
            continue
        if not value:
            if not sys.stdin.isatty():
                raise FatalError(
                    f"Git has no user.{key}. Set {variable} and run again."
                )
            while not value:  # ask again after an empty answer
                try:
                    value = input(question).strip()
                except EOFError:
                    raise FatalError(f"No user.{key} was entered.")
        if any(character in value for character in "<>\n\0"):
            raise FatalError(f"user.{key} must not contain < > or line breaks.")
        config = runtime_state.repository.get_config()  # this repository only
        config.set((b"user",), key.encode(), value.encode("utf-8", "surrogateescape"))
        config.write_to_path()
        write_log_message("INFO", f"Saved user.{key} = '{value}' in .git/config")


# Returns the author text "Name <email>" from the Git configuration and stops if either
# is missing.
# In more detail: Git requires an author name and email on every commit.
def get_identity():  # "Name <email>" from the Git configuration
    name = get_config_value((b"user",), b"name")
    email = get_config_value((b"user",), b"email")
    if not name or not email:
        raise FatalError("Set user.name and user.email in your Git configuration.")
    return f"{name} <{email}>".encode()


# Commits everything staged, with a message giving the file count and the UTC time.
# What it does and why: Records all staged changes as one commit on this computer;
#   nothing is uploaded yet.
# Files used or changed: writes Git objects and moves the branch in .git.
@with_git_lock
def commit_staged_batch():  # record the batch
    paths = get_paths_with_status(STAGED_ANY)  # staged files
    timestamp = time.strftime(
        "%Y-%m-%d %H:%M:%S UTC", time.gmtime()
    )  # current UTC time
    message = f"Auto-sync commit ({len(paths)} files) - {timestamp}"  # commit message
    for path in paths:  # each file
        write_log_message("DEBUG", f"This commit includes: {path}")  # list it
    identity = get_identity()
    write_log_message("INFO", f"Saving the staged files as a commit: {message}")
    try:
        commit_id = runtime_state.repository.get_worktree().commit(
            message=message.encode(), author=identity, committer=identity
        )
    except Exception as error:
        raise FatalError(f"Git commit failed: {error}")
    write_log_message(
        "INFO",
        f"Commit {commit_id.decode()[:7]} created on this computer (not uploaded yet)",
    )


# Returns every file of a commit as path -> (mode, object id).
# In more detail: Lists the files a commit contains, to find what changed between
#   two commits.
def get_tree_files(commit_id):  # path -> (mode, object id) of one commit
    store = runtime_state.repository.object_store
    tree = runtime_state.repository[commit_id].tree
    return {e.path: (e.mode, e.sha) for e in iter_tree_contents(store, tree)}


# Re-creates one local commit on top of a newer one, file by file. It stops if both
# sides changed the same file differently. The tree must be written with the
# repository's object format.
# What it does and why: Rebuilds one local commit on a newer base and stops on a
#   conflict.
# Files used or changed: writes Git objects in .git.
def replay_commit(commit_id, tip):  # the commit's changes on top of tip
    repository = runtime_state.repository
    original = repository[commit_id]
    base = get_tree_files(original.parents[0])
    theirs, ours = get_tree_files(commit_id), get_tree_files(tip)
    merged = dict(ours)
    for path in base.keys() | theirs.keys():
        if base.get(path) == theirs.get(path):
            continue  # this commit did not change it
        if ours.get(path) not in (base.get(path), theirs.get(path)):
            raise FatalError("Rebase conflict while pulling; a person must resolve it.")
        if path in theirs:
            merged[path] = theirs[path]
        else:
            merged.pop(path, None)
    if merged == ours:
        return tip  # already upstream
    commit = Commit()
    commit.tree = commit_tree(
        repository.object_store,
        [(path, sha, mode) for path, (mode, sha) in merged.items()],
        repository.object_format,  # without this, the tree id is SHA-1
    )
    commit.parents = [tip]
    commit.author = original.author
    commit.author_time = original.author_time
    commit.author_timezone = original.author_timezone
    commit.committer = get_identity()
    commit.commit_time = get_current_time()
    commit.commit_timezone = 0
    commit.message = original.message
    repository.object_store.add_object(commit)
    return commit.get_id(repository.object_format)


# Makes the folder and index match the rebased commit. It first refuses to continue if
# an incoming change would overwrite uncommitted work.
# What it does and why: Brings your folder in line with downloaded commits without
#   overwriting uncommitted work.
# Files used or changed: may write or delete working files and .git/index.
def update_working_files(old_id, new_id):  # like a checkout that never loses edits
    repository = runtime_state.repository
    old, new = get_tree_files(old_id), get_tree_files(new_id)
    changed = sorted(p for p in old.keys() | new.keys() if old.get(p) != new.get(p))
    dirty = set(get_paths_with_status(15))  # every kind of local change
    for path in changed:
        name = os.fsdecode(path)
        if name in dirty or (path not in old and os.path.lexists(name)):
            raise FatalError(
                f"Uncommitted '{name}' clashes with an incoming change; nothing was changed."
            )
    write_log_message(
        "DEBUG",
        f"Updating {len(changed)} file(s) in your folder to match the incoming commits",
    )
    index = repository.open_index()
    for path in changed:  # deletions first, so a folder can replace a file
        if path not in new:
            name = os.fsdecode(path)
            remove_file(name)
            del index[path]
            if os.path.dirname(name):
                try:
                    os.removedirs(os.path.dirname(name))
                except OSError:
                    pass  # the folder is not empty
    for path in changed:
        if path in new:
            mode, sha = new[path]
            name = os.fsdecode(path)
            os.makedirs(os.path.dirname(name) or ".", exist_ok=True)
            remove_file(name)
            status = build_file_from_blob(repository[sha], mode, os.fsencode(name))
            index[path] = index_entry_from_stat(status, sha, mode=mode)
    index.write()


# Replays unpushed local commits, oldest first, on top of new remote commits. Local
# merge commits are not supported.
# What it does and why: Re-applies your local commits on top of newer remote ones.
# Files used or changed: changes .git and possibly working files.
@with_git_lock
def rebase_onto_upstream():  # replay local commits on the remote ones
    repository = runtime_state.repository
    upstream = get_upstream_branch()
    local_id, upstream_id = repository.head(), repository.refs[upstream.tracking]
    write_log_message(
        "DEBUG",
        "Comparing with the remote: are there commits there that are missing here?",
    )
    if count_commits(upstream_id, local_id) == 0:  # nothing new remotely
        write_log_message("DEBUG", "No new remote commits, so no rebase is needed")
        return
    walker = repository.get_walker(
        include=[local_id], exclude=[upstream_id], order="topo", reverse=True
    )
    tip = upstream_id
    for entry in walker:  # oldest first
        if len(entry.commit.parents) != 1:
            raise FatalError(
                "A local merge commit cannot be rebased; a person must resolve it."
            )
        write_log_message(
            "DEBUG",
            f"Re-applying local commit {entry.commit.get_id(repository.object_format).decode()[:7]} on top of {tip.decode()[:7]}",
        )
        tip = replay_commit(entry.commit.get_id(repository.object_format), tip)
    update_working_files(local_id, tip)
    repository.refs.set_if_equals(b"HEAD", local_id, tip)
    write_log_message(
        "INFO",
        f"Moved local commits on top of the new ones from {upstream.name}; latest commit is now {tip.decode()[:7]}",
    )


# ---------------- Internet check ----------------

PING_HOSTS = ("1.1.1.1", "8.8.8.8")


# Sends one ICMP echo request without the external ping program. If that gives no reply
# (not permitted, or ICMP is filtered), a TCP connection to port 53 is tried.
# What it does and why: Contacts one well-known address to test the connection.
# Files used or changed: none.
def ping_host(host):
    try:
        with socket.socket(
            socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP
        ) as ping_socket:
            ping_socket.settimeout(5)
            ping_socket.connect((host, 0))
            # type 8 = echo request; the kernel fills in the id and checksum
            ping_socket.send(b"\x08\x00\x00\x00\x00\x00\x00\x01ping")
            if ping_socket.recv(1024)[:1] == b"\x00":  # 0 = echo reply
                return True
    except OSError:
        pass
    try:
        with socket.create_connection((host, 53), timeout=5):
            return True
    except OSError:
        return False


# Online means at least one of the two hosts answers.
# What it does and why: Tests the internet connection; compression continues even
#   without it.
# Files used or changed: none.
def check_internet():
    answers = []
    for host in PING_HOSTS:
        answers.append(ping_host(host))
        write_log_message(
            "DEBUG", f"Ping {host}: {'answered' if answers[-1] else 'no answer'}"
        )
    online = any(answers)
    changed = online != runtime_state.online
    runtime_state.online = online
    write_log_message(
        ("INFO" if online else "WARN") if changed else "DEBUG",
        (
            "Internet is UP"
            if online
            else "Internet is DOWN: compressing only, not pushing"
        ),
    )
    if online:
        wake_pusher.set()


# What it does and why: Repeats the internet check in the background.
# Files used or changed: none.
def watch_internet():  # background thread
    while not stopping.wait(configuration.PING_INTERVAL_SECONDS):
        check_internet()


# ---------------- Background push ----------------


# Returns the oldest commit that is not on the remote, with the files it changes, or
# None when everything is pushed.
# What it does and why: Finds the next commit that still has to be uploaded.
# Files used or changed: reads .git.
@with_git_lock
def get_oldest_unpushed_commit():
    repository = runtime_state.repository
    walker = repository.get_walker(
        include=[repository.head()],
        exclude=[repository.refs[get_upstream_branch().tracking]],
        order="topo",
        reverse=True,
    )
    entry = next(iter(walker), None)
    if entry is None:
        return None
    commit_id = entry.commit.get_id(repository.object_format)
    old = get_tree_files(entry.commit.parents[0])
    new = get_tree_files(commit_id)
    return commit_id, [p for p in old.keys() | new.keys() if old.get(p) != new.get(p)]


# Fetches, rebases if needed and pushes only the oldest unpushed commit. Returns False
# if a network job fails.
# What it does and why: Downloads remote changes, then uploads the oldest waiting
#   commit.
# Files used or changed: changes .git; may update working files with incoming
#   changes.
def push_oldest_commit():
    root = runtime_state.repository.path
    upstream = get_upstream_branch()
    timeout = configuration.GIT_NETWORK_TIMEOUT_SECONDS
    if not getattr(thread_local, "remote_tested", False):
        write_log_message("INFO", "UPLOAD: connecting to the remote to test the login")
        status, value = run_in_worker_process(
            "list remote", timeout, list_remote, root, upstream.url, get_ssh_settings()
        )
        if status != "ok":
            return False
        if value == "mismatch":
            raise FatalError(
                "The local and remote repositories use different hash formats "
                "(SHA-1 and SHA-256). Use a remote with the same format."
            )
        thread_local.remote_tested = True
    write_log_message("INFO", "UPLOAD: checking the remote for new commits")
    status, _ = run_in_worker_process(
        "fetch",
        timeout,
        fetch_remote,
        root,
        upstream.url,
        get_ssh_settings(),
        upstream.merge,
        upstream.tracking,
    )
    if status != "ok":
        return False
    rebase_onto_upstream()
    oldest = get_oldest_unpushed_commit()
    if oldest is None:
        return True
    commit_id, changed = oldest
    signatures = [get_file_signature(os.fsdecode(path)) for path in changed]
    size = sum(signature[1] for signature in signatures if signature)
    short = commit_id.decode()[:7]
    write_log_message(
        "INFO",
        f"===== PUSH STARTING: commit {short}, {len(changed)} file(s), {format_bytes(size)} =====",
    )
    started = get_current_time()
    status, _ = run_in_worker_process(
        "push",
        timeout,
        push_remote,
        root,
        upstream.push_url or upstream.url,
        get_ssh_settings(),
        upstream.merge,
        upstream.tracking,
        commit_id,
    )
    if status != "ok":
        return False
    with git_lock:
        runtime_state.pushes += 1
        runtime_state.files_pushed += len(changed)
        runtime_state.bytes_pushed += size
    write_log_message(
        "SUCCESS",
        f"===== PUSH COMPLETE: commit {short} is on the remote; took {get_current_time() - started}s =====",
    )
    return True


# Background thread: while online, pushes queued commits, oldest first. After a failure
# it waits longer each time; compression is not affected.
# What it does and why: Uploads commits while compression carries on, waiting longer
#   after each failure.
# Files used or changed: as for push_oldest_commit.
def push_in_background():
    delay, failures = get_first_retry_delay(), 0
    while not stopping.is_set():
        wake_pusher.clear()
        if not runtime_state.online or get_oldest_unpushed_commit() is None:
            write_log_message(
                "DEBUG",
                "Push thread is waiting: "
                + ("nothing to push" if runtime_state.online else "no internet"),
            )
            wake_pusher.wait(configuration.CHECK_INTERVAL_SECONDS)
            continue
        if push_oldest_commit():
            delay, failures = get_first_retry_delay(), 0
            continue
        failures += 1
        write_log_message(
            "WARN",
            f"Push attempt {failures} failed; the commit stays safe on this computer",
        )
        if 0 < configuration.NETWORK_MAX_ATTEMPTS <= failures:
            raise FatalError(f"Pull/push still failing after {failures} attempts.")
        wait_before_retry(delay)
        delay = get_next_retry_delay(delay)


# ---------------- Parallel compression ----------------

jobs = {}  # path -> thread of every PDF being processed
waiting = collections.deque()  # ready PDFs not started yet
solo_paths = set()  # PDFs that must be processed alone, with all the memory
background_threads = []


# Runs a background thread body and hands any problem to the main thread.
# What it does and why: Passes a background thread's failure to the main thread.
# Files used or changed: none.
def run_guarded(function, *arguments):
    try:
        function(*arguments)
    except StopSignal:
        pass  # shutting down
    except BaseException as error:
        write_log_message(
            "WARN", f"Background thread failed:\n{traceback.format_exc()}"
        )
        runtime_state.thread_error = error
    finally:
        wake_scheduler.set()


# What it does and why: Starts work that runs alongside the main loop.
# Files used or changed: none.
def start_thread(name, function, *arguments):
    thread = threading.Thread(
        target=run_guarded, args=(function, *arguments), name=name, daemon=True
    )
    write_log_message("DEBUG", f"Starting background thread '{name}'")
    thread.start()
    return thread


# One PDF job. A memory failure among parallel jobs queues the PDF to run alone.
# What it does and why: Runs one PDF job and schedules a solo retry if it ran out of
#   memory.
# Files used or changed: as for process_pdf_in_folder.
def process_pdf(path, solo):
    thread_local.solo = solo
    thread_local.memory_failed_mb = None
    started = time.monotonic()
    try:
        compress_and_stage_pdf(path, f"[{threading.current_thread().name}]")
    finally:
        current_steps.pop(threading.current_thread().name, None)
    with git_lock:
        runtime_state.finished += 1
    write_log_message(
        "INFO",
        f"FINISHED with '{path}' after {int(time.monotonic() - started)}s "
        f"({runtime_state.finished} done, {len(waiting)} waiting in the queue)",
    )
    failed = thread_local.memory_failed_mb is not None
    if failed and path in runtime_state.skipped_pdfs and not solo:
        if (
            configuration.PDF_WORKERS > 1
            and configuration.PDF_MEMORY_LIMIT_MB == "auto"
        ):
            write_log_message("INFO", f"'{path}' will be tried again on its own")
            del runtime_state.skipped_pdfs[path]
            solo_paths.add(path)
            return
    solo_paths.discard(path)
    update_memory_list(path)


# Starts PDF jobs while there is a free worker and room in the batch. Never waits.
# What it does and why: Gives ready PDFs to free workers while the batch has room.
# Files used or changed: the queued PDFs.
def start_pdf_jobs():
    for path, thread in list(jobs.items()):
        if not thread.is_alive():
            del jobs[path]
    if any(thread.name.startswith("solo") for thread in jobs.values()):
        return
    room = configuration.MAX_BATCH_SIZE - count_staged_files() - len(jobs)
    if room <= 0 or count_staged_bytes() >= configuration.MAX_BATCH_BYTES:
        return
    if not waiting:
        waiting.extend(list_pdfs_to_compress(room, exclude=set(jobs)))
        if waiting:
            write_log_message("INFO", f"{len(waiting)} PDF(s) are ready")
    while waiting and room > 0 and len(jobs) < configuration.PDF_WORKERS:
        path = waiting[0]
        solo = path in solo_paths
        if solo and jobs:
            return  # let the running jobs finish first
        waiting.popleft()
        if not os.path.isfile(path) or not is_pdf_finished_downloading(path):
            continue
        verify_free_disk_space()
        name = f"{'solo' if solo else 'pdf'}-{len(jobs) + 1}"
        jobs[path] = start_thread(name, process_pdf, path, solo)
        room -= 1
        if solo:
            return


# Ends helper processes and threads, and makes sure none is writing the Git index.
# What it does and why: Ends helper processes and threads before the script exits.
# Files used or changed: none directly.
def stop_background_work():
    stopping.set()
    wake_pusher.set()
    for process in multiprocessing.active_children():
        process.terminate()
    for thread in [*jobs.values(), *background_threads]:
        thread.join(10)


# ---------------- Main ----------------


# Performs all startup checks in order, pushes commits left over from an earlier run and
# then loops until stopped: PDFs, other files, push limits, heartbeat, sleep.
# What it does and why: Performs startup checks, then repeatedly compresses, stages
#   and commits until stopped.
# Files used or changed: the whole repository.
def run_synchronization():  # startup and main loop
    apply_options()  # load settings
    if configuration.LOG_LEVEL_NUMBER == 1:
        start_detailed_logging()
    elif configuration.LOG_LEVEL_NUMBER == 2:
        sys.addaudithook(log_system_event)  # file actions only
    write_log_message(
        "INFO",
        "Auto git sync starting. Line format: date time [LEVEL] [process id] function: message. DEBUG=step detail, INFO=normal events, WARN=a problem, FATAL=the script stops, SUCCESS=push done",
    )  # first message
    acquire_single_instance_lock()  # one copy only
    write_log_message("INFO", "STARTUP: Opening the Git repository")
    enter_repository_root()  # open the repository
    ensure_identity()  # fail or ask now, not at the first commit
    write_log_message("INFO", "STARTUP: Preparing the temporary folder")
    prepare_temporary_directory()  # also removes old leftovers
    write_log_message("INFO", "STARTUP: Checking the remote settings")
    verify_remote_access()  # test the login
    start_following_extra_logs()  # other logs
    log_all_options()  # show settings
    write_log_message(
        "INFO",
        "STARTUP: Looking for new and changed files (can take a while in a large repository)",
    )
    log_environment_report()  # show details
    verify_free_disk_space()  # disk check
    log_memory_list()  # PDFs an earlier run could not handle
    if configuration.CHECK_BLANK_PAGES_AT_START:
        write_log_message("INFO", "Checking new and changed PDFs for empty pages")
        scan_for_blank_pages(os.getcwd())
    write_log_message("INFO", "STARTUP: Checking the internet connection")
    check_internet()
    write_log_message(
        "INFO",
        f"Startup checks passed; {configuration.PDF_WORKERS} compression worker(s) (stop with Ctrl+C)",
    )
    runtime_state.started = runtime_state.last_push = runtime_state.last_heartbeat = (
        get_current_time()
    )  # start timers; last_push is when the last batch was committed
    background_threads.append(start_thread("ping", watch_internet))
    background_threads.append(start_thread("push", push_in_background))
    while True:  # until stopped
        wake_scheduler.clear()
        if runtime_state.thread_error:
            raise FatalError(
                f"A background thread failed: {runtime_state.thread_error}"
            )
        runtime_state.cycle += 1  # count the pass
        start_pdf_jobs()  # step 1: PDFs, several at once
        stage_other_changed_files()  # step 2: other files
        figures = get_batch_figures()  # step 3: figures
        if is_batch_ready(*figures):  # step 4: limit reached
            commit_batch()  # commit now; the push thread uploads it
        log_heartbeat_if_due(*figures)  # status line
        log_overview(*figures)
        log_progress()  # what the workers are doing
        log_completion_status()  # anything left to do?
        wake_scheduler.wait(configuration.CHECK_INTERVAL_SECONDS)


# Logs what every part of the script is doing right now.
# What it does and why: Shows what each worker, the queue and the upload are doing.
# Files used or changed: reads .git.
@with_git_lock
def log_overview(files, size, age):
    tracking = runtime_state.repository.refs[get_upstream_branch().tracking]
    write_log_message(
        "DEBUG",
        f"OVERVIEW cycle {runtime_state.cycle}: internet {'up' if runtime_state.online else 'down'}; "
        f"{len(jobs)} of {configuration.PDF_WORKERS} workers busy; {len(waiting)} PDF(s) queued; "
        f"batch {files} file(s), {format_bytes(size)}, {age}s old; "
        f"{count_commits(runtime_state.repository.head(), tracking)} commit(s) not pushed",
    )
    for path, thread in jobs.items():
        write_log_message("DEBUG", f"OVERVIEW {thread.name} is working on '{path}'")


# Says when there is nothing left to compress, and whether it has all been uploaded.
# Printed when the situation changes, and repeated every HEARTBEAT_SECONDS.
# What it does and why: Says whether anything is left to compress or upload.
# Files used or changed: reads repository status.
@with_git_lock
def log_completion_status():
    changed = get_paths_with_status(WORKTREE_CHANGED | WORKTREE_DELETED)
    failed, to_compress, others, too_large = [], set(waiting), 0, 0
    to_compress.update(path for path, thread in jobs.items() if thread.is_alive())
    for path in changed:
        signature = get_file_signature(path)
        if is_pdf(path) and signature:
            if runtime_state.skipped_pdfs.get(path) == signature:
                failed.append(path)  # given up on until the file changes
            else:
                to_compress.add(path)
        elif signature and signature[1] > configuration.GITHUB_MAX_FILE_BYTES:
            too_large += 1
        else:
            others += 1  # other changes and deletions not staged yet
    if to_compress:
        runtime_state.status_message = None  # still busy
        return
    staged = count_staged_files()
    tracking = runtime_state.repository.refs[get_upstream_branch().tracking]
    unpushed = count_commits(runtime_state.repository.head(), tracking)
    level = "INFO"
    if staged or unpushed or others:
        if not runtime_state.online:
            reason = "there is no internet"
        elif unpushed:
            reason = "the upload is in progress or about to be retried"
        else:
            reason = "they are waiting for the next batch"
        message = (
            f"COMPRESSION COMPLETE, NOT UPLOADED YET: no files are left to compress. "
            f"{staged} file(s) to commit, {others} change(s) to stage, "
            f"{unpushed} commit(s) to push; {reason}"
        )
    else:
        level = "SUCCESS"
        message = (
            "ALL DONE: there are no additional files left for compression and upload. "
            "Waiting for new or changed files"
        )
    if failed or too_large or runtime_state.oversized:
        level = "WARN"
        message = message.replace("ALL DONE:", "NOTHING LEFT TO DO, WITH EXCEPTIONS:")
        message += (
            f". NOT uploaded: {len(failed)} PDF(s) that could not be processed "
            f"{sorted(failed)[:5]}, {max(too_large, runtime_state.oversized)} file(s) too large"
        )
    now = get_current_time()
    if (
        message == runtime_state.status_message
        and now - runtime_state.status_logged < configuration.HEARTBEAT_SECONDS
    ):
        return
    runtime_state.status_message, runtime_state.status_logged = message, now
    if staged and not unpushed:  # say when the batch goes out
        left = configuration.MAX_SECONDS_BETWEEN_PUSHES - (
            now - runtime_state.last_push
        )
        message += f" (commits in at most {format_duration(max(left, 0))})"
    write_log_message(level, message)


# Commits the staged batch on this computer and wakes the push thread.
# What it does and why: Commits the staged batch and wakes the upload thread.
# Files used or changed: changes .git.
@with_git_lock
def commit_batch():
    if count_staged_files():
        commit_staged_batch()
        wake_pusher.set()
    runtime_state.last_push = get_current_time()  # restart the batch timer


# Logs the exit code and final totals and removes the temporary folder, however the
# script ends.
# What it does and why: Stops background work and removes scratch files when the
#   script ends.
# Files used or changed: deletes .git/auto-sync-tmp.
def clean_up(exit_code):  # runs however the script ends
    if not runtime_state.work_directory:  # nothing was started
        return  # done
    write_log_message(
        "INFO",
        f"Shutting down with exit code {exit_code} (0 or 130 = normal stop, anything else = error). Temporary files are removed",
    )  # report
    stop_background_work()
    if runtime_state.started:  # the loop ran
        log_statistics()  # final totals
    shutil.rmtree(runtime_state.work_directory, ignore_errors=True)  # delete it


# Signal handler for Ctrl+C and termination.
# In more detail: Ctrl+C or a stop request is turned into an exception, so clean-up
#   still happens.
def raise_stop_signal(signal_number, frame):  # signal handler
    raise StopSignal()  # leave the main loop


# Rejects command line arguments, installs the signal handlers, runs the script and
# turns each kind of ending into an exit code.
# What it does and why: Starts the script and turns each kind of ending into an exit
#   code.
# Files used or changed: none directly.
def main():  # entry point
    if len(sys.argv) > 1:  # arguments given
        print(
            f"upload.py: this script takes no arguments (got: {' '.join(sys.argv[1:])}).",
            file=sys.stderr,
        )  # explain
        return 2  # wrong usage
    for stream in (sys.stdout, sys.stderr):  # both outputs
        stream.reconfigure(errors="backslashreplace")  # odd names must not crash
    signal.signal(signal.SIGINT, raise_stop_signal)  # Ctrl+C
    signal.signal(signal.SIGTERM, raise_stop_signal)  # service stop
    exit_code = 1  # assume failure
    try:  # catch every ending
        run_synchronization()  # do the work
    except StopSignal:  # asked to stop
        write_log_message("WARN", "Stop requested (Ctrl+C or service stop)")  # report
        exit_code = 130  # usual code
    except FatalError as error:  # known serious problem
        write_log_message("FATAL", f"{error} Exiting immediately.")  # report
    except SystemExit as error:  # option error
        exit_code = error.code  # keep its code
    except Exception:  # anything unexpected
        write_log_message(
            "FATAL", f"Unexpected error:\n{traceback.format_exc()}"
        )  # details
    finally:  # always
        clean_up(exit_code)  # tidy up
    return exit_code  # result


if __name__ == "__main__":  # run directly, not as a worker
    sys.exit(main())  # start
