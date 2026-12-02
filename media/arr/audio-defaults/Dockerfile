# mkvtoolnix + the stdlib-only fixer: mkvmerge probes, mkvpropedit edits the
# header in place. Alpine's mkvtoolnix package is the CLI tools (the GUI is
# mkvtoolnix-gui).
FROM python:3.13-alpine3.22
RUN apk add --no-cache mkvtoolnix
COPY audio_defaults.py /usr/local/bin/audio_defaults.py
USER 1000:1000
ENTRYPOINT ["python3", "/usr/local/bin/audio_defaults.py"]
