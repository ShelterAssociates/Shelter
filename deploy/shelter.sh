#!/bin/bash
set -e
LOGFILE=/var/log/gunicorn/shelter.log
LOGDIR=$(dirname $LOGFILE)
NUM_WORKERS=4
# user/group to run as
USER=ubuntu
GROUP=ubuntu
cd /srv/Shelter/
source /srv/Shelter/ENV3/bin/activate
#pip freeze
test -d $LOGDIR || mkdir -p $LOGDIR
exec /srv/Shelter/ENV3/bin/gunicorn -c /srv/Shelter/deploy/gunicorn_conf.py -b 127.0.0.1:8011 -w $NUM_WORKERS --timeout 3000 --max-requests 1000 --max-requests-jitter 100 --user=$USER --group=$GROUP --log-level=info --log-file=$LOGFILE 2>>$LOGFILE shelter.wsgi:application
