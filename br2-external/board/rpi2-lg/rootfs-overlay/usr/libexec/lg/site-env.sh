# Sourced. site_env KEY prints KEY's value from site.env, taken literally apart
# from one pair of surrounding quotes. site.env must never be run as shell code:
# a password like "a b" or "x(y" would be dropped, or abort the calling script
# and print part of itself to the journal.
site_env() {
	sed -n "s/[[:space:]]*\$//; s/^[[:space:]]*$1[[:space:]]*=[[:space:]]*//p" \
		"${LG_ROOT:-}/data/etc/labgrid/site.env" 2>/dev/null |
		sed -e 's/^"\(.*\)"$/\1/' -e t -e "s/^'\(.*\)'\$/\1/" |
		tail -n 1
}
