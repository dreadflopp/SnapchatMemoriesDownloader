#!/usr/bin/env python3
"""
Snapchat Memories Downloader
Downloads media files from HTML export with GUI interface
"""

import tkinter as tk
from tkinter import ttk, filedialog, messagebox, scrolledtext
import threading
import queue
import os
import re
import zipfile
import shutil
from pathlib import Path
from urllib.parse import unquote
import requests
from bs4 import BeautifulSoup
import time
import hashlib
import sys
import random

# Debug mode - set to False to disable debug output
DEBUG = False

def debug_print(*args, **kwargs):
    """Print debug message if DEBUG is enabled"""
    if DEBUG:
        print(f"[DEBUG] {' '.join(str(arg) for arg in args)}", **kwargs)
        sys.stdout.flush()


class DownloadWorker(threading.Thread):
    """Worker thread for downloading files"""
    
    def __init__(self, worker_id, download_queue, result_queue, output_dir, 
                 flatten, headers, status_callback, progress_callback):
        super().__init__(daemon=True)
        self.worker_id = worker_id
        self.download_queue = download_queue
        self.result_queue = result_queue
        self.output_dir = Path(output_dir)
        self.flatten = flatten
        self.headers = headers
        self.status_callback = status_callback
        self.progress_callback = progress_callback
        self.stop_event = threading.Event()
        
    def run(self):
        debug_print(f"Worker {self.worker_id}: Started")
        while not self.stop_event.is_set():
            try:
                item = self.download_queue.get(timeout=1)
                if item is None:
                    debug_print(f"Worker {self.worker_id}: Received None, stopping")
                    break
                    
                url, is_get, filename, original_path = item
                debug_print(f"Worker {self.worker_id}: Processing {filename} (GET={is_get})")
                self.download_file(url, is_get, filename, original_path)
                self.download_queue.task_done()
                debug_print(f"Worker {self.worker_id}: Completed {filename}")
                
            except queue.Empty:
                continue
            except Exception as e:
                debug_print(f"Worker {self.worker_id}: Exception in run loop: {e}")
                import traceback
                debug_print(traceback.format_exc())
                self.result_queue.put(('error', self.worker_id, url if 'url' in locals() else 'unknown', str(e)))
                
    def stop(self):
        self.stop_event.set()
        
    def download_file(self, url, is_get, filename, original_path):
        """Download a single file with retry logic"""
        max_retries = 3
        retry_count = 0
        base_delay = 2  # seconds
        rate_limit_delay = 10  # seconds
        
        debug_print(f"Worker {self.worker_id}: download_file called - url={url[:50]}..., filename={filename}, is_get={is_get}")
        
        while retry_count <= max_retries and not self.stop_event.is_set():
            try:
                debug_print(f"Worker {self.worker_id}: Attempt {retry_count + 1}/{max_retries + 1}")
                
                # Download file first to get server filename
                debug_print(f"Worker {self.worker_id}: Starting download...")
                if is_get:
                    file_data, server_filename = self.download_get(url)
                else:
                    file_data, server_filename = self.download_post(url)
                
                debug_print(f"Worker {self.worker_id}: Download complete - size={len(file_data) if file_data else 0}, server_filename={server_filename}")
                
                if not file_data:
                    raise Exception("No data received")
                
                # Use server filename if available, otherwise use provided filename
                actual_filename = server_filename or filename
                debug_print(f"Worker {self.worker_id}: Using filename: {actual_filename}")
                
                final_path = self.get_unique_path(actual_filename, original_path)
                debug_print(f"Worker {self.worker_id}: Final path: {final_path}")
                
                # Check if file already exists (after getting proper filename)
                if final_path.exists():
                    debug_print(f"Worker {self.worker_id}: File already exists, skipping")
                    self.status_callback(self.worker_id, f"Already exists: {actual_filename}")
                    self.progress_callback(self.worker_id, 100)
                    self.result_queue.put(('success', self.worker_id, url, actual_filename))
                    return
                
                # Check if it's a ZIP archive before saving
                # Check both by signature and content type
                is_zip = self.is_zip_archive(file_data)
                
                # Also check if Content-Type suggests it might be an archive
                # (though we should trust the signature more)
                content_type_suggests_zip = False
                if hasattr(self, '_last_content_type'):
                    content_type_suggests_zip = any(x in self._last_content_type.lower() 
                                                   for x in ['zip', 'archive', 'octet-stream'])
                
                debug_print(f"Worker {self.worker_id}: Is ZIP archive (signature): {is_zip}")
                debug_print(f"Worker {self.worker_id}: Content-Type suggests ZIP: {content_type_suggests_zip}")
                
                # If signature says ZIP, trust it
                if is_zip:
                    debug_print(f"Worker {self.worker_id}: *** CONFIRMED ZIP ARCHIVE BY SIGNATURE ***")
                
                if is_zip:
                    debug_print(f"Worker {self.worker_id}: Processing as ZIP archive")
                    # For ZIPs, we'll extract and create a folder
                    # Use the filename (without extension) as folder name
                    folder_name = final_path.stem  # Name without extension
                    if not self.flatten:
                        # Create folder structure: output_dir/folder_name/
                        extract_base_dir = self.output_dir / folder_name
                        extract_base_dir.mkdir(parents=True, exist_ok=True)
                        debug_print(f"Worker {self.worker_id}: Created folder for archive: {extract_base_dir}")
                    else:
                        extract_base_dir = self.output_dir
                    
                    # Save ZIP temporarily to extract
                    temp_path = final_path.with_suffix('.zip.tmp')
                    debug_print(f"Worker {self.worker_id}: Saving ZIP to temp path: {temp_path}")
                    temp_path.parent.mkdir(parents=True, exist_ok=True)
                    temp_path.write_bytes(file_data)
                    debug_print(f"Worker {self.worker_id}: ZIP saved, size={temp_path.stat().st_size}")
                    
                    # Extract archive to folder (or root if flattening)
                    debug_print(f"Worker {self.worker_id}: Starting archive extraction...")
                    self.extract_archive(temp_path, extract_base_dir)
                    debug_print(f"Worker {self.worker_id}: Archive extraction complete")
                    temp_path.unlink()  # Remove the temporary ZIP file
                    debug_print(f"Worker {self.worker_id}: Temp ZIP file removed")
                else:
                    debug_print(f"Worker {self.worker_id}: Processing as regular file")
                    # Save regular file
                    final_path.parent.mkdir(parents=True, exist_ok=True)
                    debug_print(f"Worker {self.worker_id}: Writing file to {final_path}")
                    final_path.write_bytes(file_data)
                    debug_print(f"Worker {self.worker_id}: File written successfully, size={final_path.stat().st_size}")
                
                # Check if stop was requested before queuing result
                if self.stop_event.is_set():
                    debug_print(f"Worker {self.worker_id}: Stop requested, not queuing result")
                    return
                    
                self.status_callback(self.worker_id, f"Downloaded: {actual_filename}")
                self.progress_callback(self.worker_id, 100)
                self.result_queue.put(('success', self.worker_id, url, actual_filename))
                debug_print(f"Worker {self.worker_id}: Success result queued")
                return
                
            except requests.exceptions.HTTPError as e:
                debug_print(f"Worker {self.worker_id}: HTTPError - status={e.response.status_code if hasattr(e, 'response') else 'unknown'}")
                if hasattr(e, 'response') and e.response.status_code == 429:
                    # Rate limited
                    if retry_count < max_retries:
                        delay = rate_limit_delay * (retry_count + 1)
                        debug_print(f"Worker {self.worker_id}: Rate limited, retrying in {delay}s...")
                        self.status_callback(self.worker_id, f"Rate limited, retrying in {delay}s...")
                        time.sleep(delay)
                        retry_count += 1
                        continue
                elif hasattr(e, 'response') and e.response.status_code >= 500:
                    # Server error - retry with backoff
                    if retry_count < max_retries:
                        delay = min(base_delay * (2 ** retry_count), 30)
                        debug_print(f"Worker {self.worker_id}: Server error {e.response.status_code}, retrying in {delay}s...")
                        self.status_callback(self.worker_id, f"Server error, retrying in {delay}s...")
                        time.sleep(delay)
                        retry_count += 1
                        continue
                # Client error or max retries
                debug_print(f"Worker {self.worker_id}: HTTPError not retryable or max retries: {e}")
                raise
                
            except Exception as e:
                debug_print(f"Worker {self.worker_id}: Exception: {type(e).__name__}: {e}")
                import traceback
                debug_print(traceback.format_exc())
                if retry_count < max_retries:
                    delay = min(base_delay * (2 ** retry_count), 30)
                    debug_print(f"Worker {self.worker_id}: Retrying in {delay}s...")
                    self.status_callback(self.worker_id, f"Error, retrying in {delay}s...")
                    time.sleep(delay)
                    retry_count += 1
                else:
                    debug_print(f"Worker {self.worker_id}: Max retries exceeded, raising exception")
                    raise
                    
        # Max retries exceeded
        error_msg = f"Max retries exceeded for {filename}"
        debug_print(f"Worker {self.worker_id}: {error_msg}")
        self.status_callback(self.worker_id, error_msg)
        self.result_queue.put(('error', self.worker_id, url, error_msg))
        
    def download_get(self, url):
        """Download using GET request"""
        debug_print(f"Worker {self.worker_id}: GET request to {url[:50]}...")
        self.status_callback(self.worker_id, "Downloading...")
        response = requests.get(url, headers=self.headers, stream=True, timeout=30)
        debug_print(f"Worker {self.worker_id}: GET response status: {response.status_code}")
        response.raise_for_status()
        
        # Get filename from Content-Disposition header
        filename = None
        if 'Content-Disposition' in response.headers:
            debug_print(f"Worker {self.worker_id}: Content-Disposition header: {response.headers['Content-Disposition']}")
            filename = self.extract_filename_from_header(response.headers['Content-Disposition'])
            debug_print(f"Worker {self.worker_id}: Extracted filename: {filename}")
        
        # Check content type
        content_type = response.headers.get('Content-Type', 'unknown')
        debug_print(f"Worker {self.worker_id}: Content-Type: {content_type}")
        
        # Check all headers for debugging
        debug_print(f"Worker {self.worker_id}: All response headers: {dict(response.headers)}")
        
        # Download data
        debug_print(f"Worker {self.worker_id}: Reading response content...")
        data = response.content
        debug_print(f"Worker {self.worker_id}: Content read, size: {len(data)} bytes")
        
        # Check first bytes to see what we actually got
        if len(data) >= 4:
            first_bytes = data[:4]
            debug_print(f"Worker {self.worker_id}: First 4 bytes (hex): {first_bytes.hex()}")
            debug_print(f"Worker {self.worker_id}: First 4 bytes (repr): {repr(first_bytes)}")
            # ZIP signature: PK\x03\x04 = 50 4B 03 04
            if first_bytes == b'PK\x03\x04':
                debug_print(f"Worker {self.worker_id}: *** ZIP SIGNATURE DETECTED IN FIRST BYTES! ***")
            elif content_type.startswith('image/'):
                debug_print(f"Worker {self.worker_id}: Content-Type suggests image, but checking actual data...")
        
        return data, filename
        
    def download_post(self, url):
        """Download using POST request (returns URL, then GET it)"""
        debug_print(f"Worker {self.worker_id}: POST request to {url[:50]}...")
        self.status_callback(self.worker_id, "Getting download URL...")
        base_url, query_string = url.split("?", 1)
        debug_print(f"Worker {self.worker_id}: POST base_url: {base_url}, query length: {len(query_string)}")
        
        # Use headers that include browser-like headers
        post_headers = self.headers.copy()
        post_headers['Content-type'] = 'application/x-www-form-urlencoded'
        
        response = requests.post(
            base_url,
            data=query_string,
            headers=post_headers,
            timeout=30
        )
        debug_print(f"Worker {self.worker_id}: POST response status: {response.status_code}")
        response.raise_for_status()
        
        file_url = response.text.strip()
        debug_print(f"Worker {self.worker_id}: POST returned URL: {file_url}")
        if not file_url.startswith(('http://', 'https://')):
            raise Exception(f"Invalid URL returned: {file_url}")
        
        # Now GET the actual file
        debug_print(f"Worker {self.worker_id}: Fetching file from returned URL...")
        return self.download_get(file_url)
        
    def extract_filename_from_header(self, content_disposition):
        """Extract filename from Content-Disposition header"""
        match = re.search(r'filename[^;=\n]*=(([\'"]).*?\2|[^;\n]*)', content_disposition)
        if match and match.group(1):
            filename = match.group(1).strip('\'"')
            # Handle RFC 5987 encoded filenames
            if filename.startswith("UTF-8''"):
                filename = unquote(filename[7:])
            return filename.strip()
        return None
        
    def get_unique_path(self, filename, original_path):
        """Get unique file path, handling conflicts"""
        sanitized = self.sanitize_filename(filename)
        
        if self.flatten:
            # Flatten: put all files in root output directory
            base_path = self.output_dir / sanitized
        else:
            # Preserve structure: use original_path as base
            if original_path:
                base_path = self.output_dir / original_path / sanitized
            else:
                base_path = self.output_dir / sanitized
        
        # Check for conflicts and append number if needed
        if not base_path.exists():
            return base_path
            
        # File exists, find unique name
        stem = base_path.stem
        suffix = base_path.suffix
        parent = base_path.parent
        counter = 1
        
        while True:
            new_name = f"{stem}_{counter}{suffix}"
            new_path = parent / new_name
            if not new_path.exists():
                return new_path
            counter += 1
            
    def sanitize_filename(self, filename):
        """Sanitize filename for filesystem"""
        # Remove path separators
        filename = filename.split('/')[-1].split('\\')[-1]
        # Remove invalid characters
        filename = re.sub(r'[<>:"|?*]', '_', filename)
        return filename or 'download'
        
    def is_zip_archive(self, data):
        """Check if data is a ZIP archive"""
        if len(data) < 4:
            return False
        # ZIP files start with PK\x03\x04
        return data[:4] == b'PK\x03\x04'
        
    def extract_archive(self, zip_path, extract_base_dir):
        """Extract ZIP archive to a directory"""
        debug_print(f"Worker {self.worker_id}: Extracting archive {zip_path} to {extract_base_dir}")
        self.status_callback(self.worker_id, f"Extracting {zip_path.name}...")
        
        try:
            debug_print(f"Worker {self.worker_id}: Opening ZIP file...")
            with zipfile.ZipFile(zip_path, 'r') as zip_ref:
                members = zip_ref.namelist()
                debug_print(f"Worker {self.worker_id}: ZIP contains {len(members)} members")
                file_count = 0
                
                for member in members:
                    # Check if stop was requested
                    if self.stop_event.is_set():
                        debug_print(f"Worker {self.worker_id}: Stop requested during archive extraction")
                        break
                        
                    if member.endswith('/'):
                        debug_print(f"Worker {self.worker_id}: Skipping directory: {member}")
                        continue  # Skip directories
                        
                    debug_print(f"Worker {self.worker_id}: Extracting member: {member}")
                    # Get file data
                    file_data = zip_ref.read(member)
                    debug_print(f"Worker {self.worker_id}: Member {member} read, size: {len(file_data)} bytes")
                    
                    # Determine output path
                    member_filename = member.split('/')[-1]  # Get just filename
                    if self.flatten:
                        # Flatten: extract all files to root (extract_base_dir is output_dir)
                        debug_print(f"Worker {self.worker_id}: Flatten mode - extracting to root")
                        output_path = self.get_unique_path(member_filename, None)
                    else:
                        # Preserve structure: extract to extract_base_dir/folder_structure
                        # extract_base_dir is already the folder for this archive
                        sanitized_member = self.sanitize_filename(member)
                        output_path = Path(extract_base_dir) / sanitized_member
                        
                        # Handle conflicts
                        if output_path.exists():
                            debug_print(f"Worker {self.worker_id}: Path exists, finding unique name: {output_path}")
                            stem = output_path.stem
                            suffix = output_path.suffix
                            parent = output_path.parent
                            counter = 1
                            while output_path.exists():
                                new_name = f"{stem}_{counter}{suffix}"
                                output_path = parent / new_name
                                counter += 1
                            debug_print(f"Worker {self.worker_id}: Using unique name: {output_path}")
                    
                    # Check again before saving (in case stop was pressed during processing)
                    if self.stop_event.is_set():
                        debug_print(f"Worker {self.worker_id}: Stop requested before saving extracted file")
                        break
                        
                    debug_print(f"Worker {self.worker_id}: Saving extracted file to: {output_path}")
                    # Save extracted file
                    output_path.parent.mkdir(parents=True, exist_ok=True)
                    output_path.write_bytes(file_data)
                    file_count += 1
                    debug_print(f"Worker {self.worker_id}: File saved successfully, size: {output_path.stat().st_size}")
                
                debug_print(f"Worker {self.worker_id}: Archive extraction complete, extracted {file_count} files")
                    
        except zipfile.BadZipFile as e:
            debug_print(f"Worker {self.worker_id}: BadZipFile error: {e}")
            self.status_callback(self.worker_id, f"Warning: {zip_path.name} is not a valid ZIP")
        except Exception as e:
            debug_print(f"Worker {self.worker_id}: Error extracting archive: {e}")
            import traceback
            debug_print(traceback.format_exc())
            raise


class MemoriesDownloaderGUI:
    """Main GUI application"""
    
    def __init__(self, root):
        self.root = root
        self.root.title("Snapchat Memories Downloader")
        self.root.geometry("900x700")
        
        # Variables
        self.html_file = tk.StringVar()
        self.worker_count = tk.IntVar(value=5)
        self.flatten_structure = tk.StringVar(value="No")
        self.is_downloading = False
        self.should_stop = False
        
        # Download state
        self.download_queue = queue.Queue()
        self.result_queue = queue.Queue()
        self.workers = []
        self.downloaded_count = 0
        self.failed_count = 0
        self.total_count = 0
        
        self.setup_ui()
        self.check_result_queue()
        
    def setup_ui(self):
        """Setup the user interface"""
        # Main container
        main_frame = ttk.Frame(self.root, padding="10")
        main_frame.grid(row=0, column=0, sticky=(tk.W, tk.E, tk.N, tk.S))
        
        # Configure grid weights
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)
        main_frame.columnconfigure(1, weight=1)
        
        # File selection
        row = 0
        ttk.Label(main_frame, text="HTML File:").grid(row=row, column=0, sticky=tk.W, pady=5)
        ttk.Entry(main_frame, textvariable=self.html_file, width=50).grid(
            row=row, column=1, sticky=(tk.W, tk.E), pady=5, padx=5
        )
        ttk.Button(main_frame, text="Browse", command=self.browse_html_file).grid(
            row=row, column=2, pady=5
        )
        
        # Worker count
        row += 1
        ttk.Label(main_frame, text="Workers:").grid(row=row, column=0, sticky=tk.W, pady=5)
        worker_combo = ttk.Combobox(
            main_frame, textvariable=self.worker_count, 
            values=[1, 2, 3, 4, 5, 6, 7, 8, 9, 10],
            state="readonly", width=10
        )
        worker_combo.grid(row=row, column=1, sticky=tk.W, pady=5, padx=5)
        
        # Flatten structure
        row += 1
        ttk.Label(main_frame, text="Flatten Structure:").grid(row=row, column=0, sticky=tk.W, pady=5)
        flatten_combo = ttk.Combobox(
            main_frame, textvariable=self.flatten_structure,
            values=["No", "Yes"],
            state="readonly", width=10
        )
        flatten_combo.grid(row=row, column=1, sticky=tk.W, pady=5, padx=5)
        
        # Buttons
        row += 1
        button_frame = ttk.Frame(main_frame)
        button_frame.grid(row=row, column=0, columnspan=3, pady=10, sticky=(tk.W, tk.E))
        
        ttk.Button(button_frame, text="Test Download (100 files)", 
                  command=self.test_download).pack(side=tk.LEFT, padx=5)
        ttk.Button(button_frame, text="Download All", 
                  command=self.download_all).pack(side=tk.LEFT, padx=5)
        ttk.Button(button_frame, text="Stop", 
                  command=self.stop_download).pack(side=tk.LEFT, padx=5)
        
        # Progress frame
        row += 1
        progress_frame = ttk.LabelFrame(main_frame, text="Progress", padding="10")
        progress_frame.grid(row=row, column=0, columnspan=3, sticky=(tk.W, tk.E, tk.N, tk.S), pady=10)
        progress_frame.columnconfigure(0, weight=1)
        progress_frame.rowconfigure(1, weight=1)
        main_frame.rowconfigure(row, weight=1)
        
        # Overall progress
        self.overall_progress = ttk.Progressbar(progress_frame, mode='determinate')
        self.overall_progress.grid(row=0, column=0, sticky=(tk.W, tk.E), pady=5)
        
        self.overall_label = ttk.Label(progress_frame, text="Ready")
        self.overall_label.grid(row=0, column=1, padx=5)
        
        # Status text label
        self.progress_text = ttk.Label(progress_frame, text="Ready", font=("Arial", 10))
        self.progress_text.grid(row=0, column=2, padx=5)
        
        # Worker progress frame (scrollable)
        canvas = tk.Canvas(progress_frame, height=300)
        scrollbar = ttk.Scrollbar(progress_frame, orient="vertical", command=canvas.yview)
        scrollable_frame = ttk.Frame(canvas)
        
        scrollable_frame.bind(
            "<Configure>",
            lambda e: canvas.configure(scrollregion=canvas.bbox("all"))
        )
        
        canvas.create_window((0, 0), window=scrollable_frame, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)
        
        canvas.grid(row=1, column=0, sticky=(tk.W, tk.E, tk.N, tk.S))
        scrollbar.grid(row=1, column=1, sticky=(tk.N, tk.S))
        
        self.worker_frame = scrollable_frame
        
        # Status log
        row += 1
        log_frame = ttk.LabelFrame(main_frame, text="Status Log", padding="10")
        log_frame.grid(row=row, column=0, columnspan=3, sticky=(tk.W, tk.E, tk.N, tk.S), pady=10)
        log_frame.columnconfigure(0, weight=1)
        log_frame.rowconfigure(0, weight=1)
        main_frame.rowconfigure(row, weight=1)
        
        self.log_text = scrolledtext.ScrolledText(log_frame, height=8, wrap=tk.WORD)
        self.log_text.grid(row=0, column=0, sticky=(tk.W, tk.E, tk.N, tk.S))
        
    def browse_html_file(self):
        """Browse for HTML file"""
        filename = filedialog.askopenfilename(
            title="Select HTML file",
            filetypes=[("HTML files", "*.html"), ("All files", "*.*")]
        )
        if filename:
            self.html_file.set(filename)
            
    def parse_html(self):
        """Parse HTML file and extract download URLs"""
        html_path = self.html_file.get()
        if not html_path or not os.path.exists(html_path):
            messagebox.showerror("Error", "Please select a valid HTML file")
            return None
            
        try:
            debug_print(f"GUI: Parsing HTML file: {html_path}")
            debug_print(f"GUI: Reading HTML file...")
            with open(html_path, 'r', encoding='utf-8') as f:
                html_content = f.read()
            debug_print(f"GUI: HTML file read, size: {len(html_content)} bytes")
            
            debug_print(f"GUI: Parsing with BeautifulSoup...")
            soup = BeautifulSoup(html_content, 'html.parser')
            debug_print(f"GUI: BeautifulSoup parsing complete")
                
            downloads = []
            
            debug_print(f"GUI: Finding download links...")
            # Find all download links
            links = soup.find_all('a', onclick=True)
            debug_print(f"GUI: Found {len(links)} links with onclick attribute")
            
            for i, link in enumerate(links):
                onclick = link.get('onclick', '')
                match = re.search(r"downloadMemories\('(.+?)',\s*this,\s*(true|false)\)", onclick)
                
                if match:
                    url = match.group(1)
                    is_get = match.group(2) == 'true'
                    
                    # Try to extract filename from URL or use default
                    filename = self.extract_filename_from_url(url)
                    
                    # Get parent row for context (date, media type, location)
                    row = link.find_parent('tr')
                    path_parts = []
                    if row:
                        cells = row.find_all('td')
                        if len(cells) >= 2:
                            # Could use date/media type for folder structure
                            pass
                    
                    downloads.append((url, is_get, filename, None))
                    if (i + 1) % 100 == 0:
                        debug_print(f"GUI: Parsed {i + 1} download links so far...")
                    
            debug_print(f"GUI: HTML parsing complete, found {len(downloads)} downloads")
            return downloads
            
        except Exception as e:
            messagebox.showerror("Error", f"Failed to parse HTML: {str(e)}")
            return None
            
    def extract_filename_from_url(self, url):
        """Extract a default filename from URL"""
        try:
            from urllib.parse import urlparse
            path = urlparse(url).path
            filename = os.path.basename(path) or 'download'
            return filename
        except:
            return 'download'
            
    def test_download(self):
        """Test download with 100 random files"""
        downloads = self.parse_html()
        if downloads:
            # Shuffle the list to randomize, then take first 100
            shuffled = downloads.copy()
            random.shuffle(shuffled)
            if len(shuffled) > 100:
                random_downloads = shuffled[:100]
            else:
                random_downloads = shuffled
            self.start_download(random_downloads)
            
    def download_all(self):
        """Download all files"""
        downloads = self.parse_html()
        if downloads:
            self.start_download(downloads)
            
    def start_download(self, downloads):
        """Start downloading files"""
        debug_print(f"GUI: start_download called with {len(downloads)} downloads")
        
        if self.is_downloading:
            debug_print(f"GUI: Download already in progress, ignoring request")
            messagebox.showwarning("Warning", "Download already in progress")
            return
            
        if not downloads:
            debug_print(f"GUI: No downloads to process")
            messagebox.showwarning("Warning", "No files to download")
            return
            
        # Ask for output directory
        debug_print(f"GUI: Asking for output directory...")
        output_dir = filedialog.askdirectory(title="Select output directory")
        if not output_dir:
            debug_print(f"GUI: No output directory selected, cancelling")
            return
            
        debug_print(f"GUI: Output directory: {output_dir}")
        self.output_dir = Path(output_dir)
        self.is_downloading = True
        self.should_stop = False
        self.downloaded_count = 0
        self.failed_count = 0
        self.total_count = len(downloads)
        debug_print(f"GUI: Download state initialized - total: {self.total_count}")
        
        # Clear previous worker progress
        for widget in self.worker_frame.winfo_children():
            widget.destroy()
            
        # Create worker progress bars
        num_workers = self.worker_count.get()
        self.worker_progress = {}
        self.worker_labels = {}
        self.worker_status = {}
        
        for i in range(num_workers):
            frame = ttk.Frame(self.worker_frame)
            frame.pack(fill=tk.X, pady=2)
            
            label = ttk.Label(frame, text=f"Worker {i+1}:", width=10)
            label.pack(side=tk.LEFT, padx=5)
            
            progress = ttk.Progressbar(frame, mode='determinate', length=200)
            progress.pack(side=tk.LEFT, padx=5, fill=tk.X, expand=True)
            
            status_label = ttk.Label(frame, text="Idle", width=30)
            status_label.pack(side=tk.LEFT, padx=5)
            
            self.worker_progress[i] = progress
            self.worker_labels[i] = status_label
            self.worker_status[i] = "Idle"
            
        # Setup headers - match browser behavior to get archives instead of individual files
        # Browsers send these headers automatically, Python requests doesn't
        headers = {
            'X-Snap-Route-Tag': 'mem-dmd',
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Accept': '*/*',  # Browser default - accept any content type
            'Accept-Language': 'en-US,en;q=0.9',
            'Accept-Encoding': 'gzip, deflate, br',
            'Referer': 'file:///' + str(Path(self.html_file.get()).absolute()).replace('\\', '/') if self.html_file.get() else '',
            'Origin': 'null',  # file:// protocol uses null origin
        }
        
        # Create download queue
        self.download_queue = queue.Queue()
        self.result_queue = queue.Queue()
        
        # Add downloads to queue
        for download in downloads:
            self.download_queue.put(download)
            
        # Create and start workers
        self.workers = []
        flatten = self.flatten_structure.get() == "Yes"
        
        for i in range(num_workers):
            worker = DownloadWorker(
                i, self.download_queue, self.result_queue, self.output_dir,
                flatten, headers, self.update_worker_status, self.update_worker_progress
            )
            worker.start()
            self.workers.append(worker)
            
        # Update UI
        self.overall_progress['maximum'] = self.total_count
        self.overall_progress['value'] = 0
        self.overall_label.config(text=f"0 / {self.total_count}")
        status_msg = f"Starting download of {self.total_count} files..."
        if hasattr(self, 'progress_text'):
            self.progress_text.config(text=status_msg)
        self.log_text.insert(tk.END, f"{status_msg}\n")
        self.log_text.see(tk.END)
        debug_print(f"GUI: Status updated to: {status_msg}")
        
        # Start checking result queue
        debug_print(f"GUI: Starting queue checking...")
        self.root.after(100, self.check_result_queue)
        
    def stop_download(self):
        """Stop current download"""
        if self.is_downloading:
            debug_print(f"GUI: Stop button pressed")
            self.should_stop = True
            
            # Stop all workers first
            for worker in self.workers:
                worker.stop()
            
            # Process any remaining queue items before stopping
            debug_print(f"GUI: Processing remaining queue items...")
            self.process_remaining_queue()
            
            # Now mark as stopped
            self.is_downloading = False
            self.log_text.insert(tk.END, "Stopped.\n")
            self.log_text.see(tk.END)
            
            # Update status immediately
            total_processed = self.downloaded_count + self.failed_count
            if hasattr(self, 'progress_text'):
                self.progress_text.config(text="Stopped")
            self.overall_label.config(text=f"Stopped - {total_processed} / {self.total_count}")
            self.overall_progress['value'] = total_processed
            
            debug_print(f"GUI: Stop complete - processed {total_processed}/{self.total_count}")
            
    def update_worker_status(self, worker_id, status):
        """Update worker status message"""
        self.worker_status[worker_id] = status
        if worker_id in self.worker_labels:
            self.root.after(0, lambda wid=worker_id, s=status: 
                          self.worker_labels[wid].config(text=s[:30] if len(s) > 30 else s))
        
    def update_worker_progress(self, worker_id, percent):
        """Update worker progress bar"""
        if worker_id in self.worker_progress:
            self.root.after(0, lambda wid=worker_id, p=percent: 
                          self.worker_progress[wid].config(value=p))
        
    def process_remaining_queue(self):
        """Process any remaining items in the result queue"""
        try:
            while True:
                result = self.result_queue.get_nowait()
                debug_print(f"GUI: Processing remaining result: {result}")
                result_type, worker_id, url, info = result
                
                if result_type == 'success':
                    self.downloaded_count += 1
                    self.log_text.insert(tk.END, f"✓ {info}\n")
                elif result_type == 'error':
                    self.failed_count += 1
                    self.log_text.insert(tk.END, f"✗ Error: {info}\n")
                    
                # Update overall progress
                total_processed = self.downloaded_count + self.failed_count
                self.overall_progress['value'] = total_processed
                self.overall_label.config(
                    text=f"{total_processed} / {self.total_count} "
                         f"({self.downloaded_count} success, {self.failed_count} failed)"
                )
                self.log_text.see(tk.END)
        except queue.Empty:
            pass
    
    def check_result_queue(self):
        """Check for download results and update UI"""
        if not self.is_downloading or self.should_stop:
            debug_print(f"GUI: Not downloading or stopped, skipping queue check")
            return
            
        try:
            processed_any = False
            while True:
                result = self.result_queue.get_nowait()
                processed_any = True
                debug_print(f"GUI: Received result from queue: {result}")
                result_type, worker_id, url, info = result
                
                if result_type == 'success':
                    self.downloaded_count += 1
                    debug_print(f"GUI: Success - {info} (total: {self.downloaded_count}/{self.total_count})")
                    self.log_text.insert(tk.END, f"✓ {info}\n")
                elif result_type == 'error':
                    self.failed_count += 1
                    debug_print(f"GUI: Error - {info} (total failed: {self.failed_count}/{self.total_count})")
                    self.log_text.insert(tk.END, f"✗ Error: {info}\n")
                    
                # Update overall progress
                total_processed = self.downloaded_count + self.failed_count
                debug_print(f"GUI: Progress - {total_processed}/{self.total_count}")
                self.overall_progress['value'] = total_processed
                self.overall_label.config(
                    text=f"{total_processed} / {self.total_count} "
                         f"({self.downloaded_count} success, {self.failed_count} failed)"
                )
                
                # Update progress text in status area
                if hasattr(self, 'progress_text'):
                    status_msg = f"Downloaded {total_processed} of {self.total_count} files..."
                    self.progress_text.config(text=status_msg)
                    debug_print(f"GUI: Status text updated to: {status_msg}")
                
                self.log_text.see(tk.END)
                
                # Check if done
                if total_processed >= self.total_count:
                    debug_print(f"GUI: All downloads complete! (downloaded: {self.downloaded_count}, failed: {self.failed_count})")
                    # Process any remaining results first, then complete
                    break
                    
        except queue.Empty:
            if processed_any:
                debug_print(f"GUI: Processed results, queue now empty")
            pass
            
        # Check if we're done after processing queue
        if self.is_downloading and not self.should_stop:
            total_processed = self.downloaded_count + self.failed_count
            debug_print(f"GUI: Checking completion - {total_processed}/{self.total_count}, is_downloading={self.is_downloading}, should_stop={self.should_stop}")
            
            if total_processed >= self.total_count:
                debug_print(f"GUI: Triggering download_complete after queue processing")
                self.download_complete()
            else:
                # Schedule next check
                debug_print(f"GUI: Scheduling next queue check in 100ms")
                self.root.after(100, self.check_result_queue)
        else:
            debug_print(f"GUI: Not downloading or stopped, not scheduling queue check")
            
    def download_complete(self):
        """Handle download completion"""
        debug_print(f"GUI: download_complete called - downloaded: {self.downloaded_count}, failed: {self.failed_count}")
        
        if not self.is_downloading:
            debug_print(f"GUI: Already marked as complete, ignoring duplicate call")
            return
            
        self.is_downloading = False
        
        # Stop all workers
        debug_print(f"GUI: Stopping {len(self.workers)} workers...")
        for i, worker in enumerate(self.workers):
            debug_print(f"GUI: Stopping worker {i}...")
            worker.stop()
            
        # Wait for workers to finish
        debug_print(f"GUI: Waiting for workers to finish...")
        for i, worker in enumerate(self.workers):
            debug_print(f"GUI: Joining worker {i}...")
            worker.join(timeout=2)
            debug_print(f"GUI: Worker {i} joined")
            
        debug_print(f"GUI: All workers stopped, showing completion message")
        
        # Show completion message
        if self.failed_count == 0:
            message = f"Download complete!\n\n{self.downloaded_count} files downloaded successfully."
            debug_print(f"GUI: Showing success message")
            messagebox.showinfo("Success", message)
        else:
            message = (f"Download complete with errors!\n\n"
                      f"Success: {self.downloaded_count}\n"
                      f"Failed: {self.failed_count}")
            debug_print(f"GUI: Showing warning message with errors")
            messagebox.showwarning("Completed with Errors", message)
            
        self.log_text.insert(tk.END, f"\n{'='*50}\n")
        self.log_text.insert(tk.END, f"Download complete: {self.downloaded_count} success, {self.failed_count} failed\n")
        self.log_text.see(tk.END)
        debug_print(f"GUI: download_complete finished")


def main():
    root = tk.Tk()
    app = MemoriesDownloaderGUI(root)
    root.mainloop()


if __name__ == "__main__":
    main()

