create table if not exists users(id integer primary key, username text unique not null, password_hash text not null, created_at text not null);
create table if not exists materials(id integer primary key, name text unique not null, buy_price real default 0, sell_price real default 0, stock_kg real default 0, stock_value real default 0);
create table if not exists parties(id integer primary key, name text not null, kind text not null, unique(name, kind));
create table if not exists intakes(id integer primary key, date text, party_id int, material_id int, gross real, net real, price real, cost real);
create table if not exists sorts(id integer primary key, date text, material_id int, kg real, loss_kg real, process_cost real);
create table if not exists sort_outputs(id integer primary key, sort_id int, material_id int, kg real);
create table if not exists sales(id integer primary key, date text, party_id int, material_id int, kg real, price real, revenue real, cogs real);
create table if not exists losses(id integer primary key, date text, material_id int, kg real, value real, reason text);
create table if not exists payments(id integer primary key, date text, kind text, party_id int, amount real, method text);
