PREFIX ?= /usr/local
LIBDIR = $(PREFIX)/lib/homelab-watchdog
.PHONY: install gate voter-gate check
install:
	@cli="$(DESTDIR)$(PREFIX)/bin/homelab-watchdog"; \
	if test -L "$$cli"; then \
	  test "$$(readlink "$$cli")" = ../lib/homelab-watchdog/watchdog || { echo "Refusing to replace managed watchdog link" >&2; exit 1; }; \
	elif test -e "$$cli"; then echo "Refusing to replace unmanaged watchdog entrypoint" >&2; exit 1; fi
	install -d "$(DESTDIR)$(LIBDIR)/runtime" "$(DESTDIR)$(PREFIX)/bin"
	install -m755 watchdog "$(DESTDIR)$(LIBDIR)/watchdog"
	install -m644 runtime/*.py "$(DESTDIR)$(LIBDIR)/runtime/"
	install -m755 runtime/external-probe runtime/fresh-tunnels "$(DESTDIR)$(LIBDIR)/runtime/"
	ln -sfn ../lib/homelab-watchdog/watchdog "$(DESTDIR)$(PREFIX)/bin/homelab-watchdog"
gate:
	CGO_ENABLED=0 go build -trimpath -o vpn-transit-gate gate/main.go
	$(CC) -static -O2 -Wall -Wextra -Werror -o vpn-direct-gate direct-gate/main.c
voter-gate:
	$(CC) -static -O2 -Wall -Wextra -Werror -DVOTER_ADMISSION_BARRIER -DVOTER_LIFETIME_OWNER -o vpn-direct-voter-gate direct-gate/main.c
check:
	python3 -m unittest discover -s tests -p 'test_*.py'
