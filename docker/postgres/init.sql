-- Runs once, when the pgdata volume is first created. The disposable database the `db` tests truncate.
CREATE DATABASE factcheck_test ENCODING 'UTF8';
