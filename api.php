<?php
header('Content-Type: application/json; charset=utf-8');

$dbPath = getenv('DB_PATH') ?: __DIR__ . DIRECTORY_SEPARATOR . 'recycling.db';
$token = getenv('PHP_API_TOKEN');
$provided = $_SERVER['HTTP_X_API_TOKEN'] ?? '';

if (!$token || !hash_equals($token, $provided)) {
    http_response_code(401);
    echo json_encode(['error' => 'Unauthorized']);
    exit;
}

try {
    $db = new PDO('sqlite:' . $dbPath, null, null, [
        PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION,
        PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC,
    ]);

    $summary = [];
    $summary['stock_kg'] = (float) $db->query('SELECT COALESCE(SUM(stock_kg), 0) FROM materials')->fetchColumn();
    $summary['stock_value'] = (float) $db->query('SELECT COALESCE(SUM(stock_value), 0) FROM materials')->fetchColumn();
    $summary['purchases'] = (float) $db->query('SELECT COALESCE(SUM(cost), 0) FROM intakes')->fetchColumn();
    $summary['sales'] = (float) $db->query('SELECT COALESCE(SUM(revenue), 0) FROM sales')->fetchColumn();
    $summary['materials'] = $db->query('SELECT name, stock_kg, stock_value FROM materials ORDER BY name')->fetchAll();

    echo json_encode($summary);
} catch (Throwable $error) {
    http_response_code(500);
    echo json_encode(['error' => 'Unable to read inventory']);
}
