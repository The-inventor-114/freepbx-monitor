<?php
declare(strict_types=1);
require __DIR__.'/../../collector/freepbx_inventory.php';

// This script intentionally refuses non-CI or non-fixture databases.
$dsn = getenv('INVENTORY_TEST_DSN') ?: '';
if (getenv('GITHUB_ACTIONS') !== 'true' || !preg_match('/^mysql:host=127\.0\.0\.1;port=[0-9]+;dbname=monitor_fixture$/D', $dsn)) {
    fwrite(STDERR, "fixture_database_required\n");
    exit(1);
}

function check(bool $condition): void
{
    if (!$condition) { throw new RuntimeException('integration_assertion_failed'); }
}

try {
    $db = new PDO($dsn, 'root', 'fixture-root', [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION]);
    $db->exec('CREATE TABLE users (extension VARCHAR(20), name VARCHAR(100)) ENGINE=InnoDB');
    $db->exec('CREATE TABLE devices (id VARCHAR(20), tech VARCHAR(10), user VARCHAR(20), devicetype VARCHAR(20), dial VARCHAR(255)) ENGINE=InnoDB');
    $db->exec('CREATE TABLE trunks (trunkid INT, name VARCHAR(100), tech VARCHAR(10), channelid VARCHAR(100), disabled VARCHAR(5)) ENGINE=InnoDB');
    $db->exec('CREATE TABLE pjsip (id VARCHAR(20), keyword VARCHAR(40), data VARCHAR(255)) ENGINE=InnoDB');
    $db->exec('CREATE TABLE iax (id VARCHAR(40), data VARCHAR(255)) ENGINE=InnoDB');
    $db->exec("INSERT INTO users VALUES ('101','Demo'),('102','')");
    $db->exec("INSERT INTO devices VALUES ('51','pjsip','101','fixed','PJSIP/phone-a')");
    $db->exec("INSERT INTO trunks VALUES (7,'Demo trunk','pjsip','','off'),(8,'Old peer','iax','peer-a','on')");
    $db->exec("INSERT INTO pjsip VALUES ('7','trunk_name','provider-a'),('7','registration','send'),('7','secret','never-export-sip')");
    $db->exec("INSERT INTO iax VALUES ('tr-reg-8','never-export-iax')");

    $first = \FreepbxMonitor\read_inventory($db);
    check(count($first['inventory']['extensions']) === 2);
    check($first['inventory']['extensions'][0]['devices'][0]['endpoint'] === 'phone-a');
    check($first['inventory']['trunks'][0]['registration_id'] === 'provider-a');
    check($first['inventory']['trunks'][1]['registration_required'] === true);
    check(!str_contains(json_encode($first, JSON_THROW_ON_ERROR), 'never-export'));
    check(!$db->inTransaction());

    $db->exec('START TRANSACTION READ ONLY');
    $blocked = false;
    try { $db->exec("UPDATE users SET name='write-must-be-blocked'"); }
    catch (PDOException $error) { $blocked = true; }
    finally { $db->exec('ROLLBACK'); }
    check($blocked);
    check($db->query("SELECT name FROM users WHERE extension='101'")->fetchColumn() === 'Demo');

    // Add/remove metadata between exports; each export must rediscover the whole inventory.
    $db->exec("DELETE FROM users WHERE extension='101'");
    $db->exec("INSERT INTO users VALUES ('103','Added')");
    $next = \FreepbxMonitor\read_inventory($db);
    check(array_column($next['inventory']['extensions'], 'id') === ['102', '103']);
    check($next['unmapped_devices'] === 1);

    $db->exec('ALTER TABLE devices ENGINE=MyISAM');
    $failed = false;
    try { \FreepbxMonitor\read_inventory($db); }
    catch (RuntimeException $error) { $failed = true; }
    check($failed && !$db->inTransaction());
    echo "MariaDB integration: read-only transaction, mappings, redaction, rediscovery and failure checks passed\n";
} catch (Throwable $error) {
    fwrite(STDERR, "fixture_database_check_failed\n");
    exit(1);
}
